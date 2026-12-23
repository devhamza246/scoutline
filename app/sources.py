"""Lead sources. `SampleSource` serves fictional leads for the sandbox; `ApolloSource` talks to Apollo's people-search API.
Both return the same candidate shape, and every candidate passes the same business-email check before it is stored."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Protocol
from urllib.parse import urlsplit

import httpx

from . import sample_world
from .config import Settings

FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "hotmail.com", "outlook.com", "live.com", "msn.com",
             "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "gmx.de", "mail.com", "yandex.com",
             "qq.com", "163.com", "zoho.com", "tutanota.com", "fastmail.com"}
DISPOSABLE = {"mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com", "trashmail.com", "yopmail.com"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)$")


def business_email_problem(email: str) -> str | None:
    """None if this looks like a business address, else why not. Outreach is business-to-business only."""
    m = EMAIL_RE.match(email or "")
    if not m:
        return "not a valid email address"
    domain = m.group(1).lower()
    if domain in FREE_MAIL:
        return f"{domain} is a personal mailbox provider (business emails only)"
    if domain in DISPOSABLE:
        return f"{domain} is a disposable mailbox provider"
    if "email_not_unlocked" in email:
        return "the email address is locked by the data provider"
    return None


@dataclass
class ICP:
    name: str = "ICP"
    industry: str = ""
    min_size: int | None = None
    max_size: int | None = None
    titles: list[str] = field(default_factory=list)
    offer: str = ""
    wanted: int = 10


@dataclass
class Candidate:
    source: str
    external_id: str
    first_name: str
    last_name: str
    title: str
    email: str
    company_name: str
    company_domain: str
    company_size: int | None = None
    industry: str = ""

    @property
    def email_domain(self) -> str:
        return self.email.rsplit("@", 1)[-1].lower()


class LeadSource(Protocol):
    def find(self, icp: ICP, limit: int) -> Iterable[Candidate]: ...


def _matches(icp: ICP, size: int | None, industry: str, title: str) -> bool:
    if icp.industry and icp.industry.lower() not in industry.lower() and industry.lower() not in icp.industry.lower():
        return False
    if size is not None:
        if icp.min_size is not None and size < icp.min_size:
            return False
        if icp.max_size is not None and size > icp.max_size:
            return False
    if icp.titles and not any(t.lower() in title.lower() for t in icp.titles):
        return False
    return True


class SampleSource:
    def find(self, icp: ICP, limit: int) -> list[Candidate]:
        out = []
        for r in sample_world.leads():
            if _matches(icp, r["company_size"], r["industry"], r["title"]):
                out.append(Candidate(source="sample", **r))
            if len(out) >= limit:
                break
        return out


class ApolloSource:
    """Apollo.io: a people search (free, returns no email addresses), then enrichment to unlock the addresses, which costs one credit
    per person. Written against Apollo's public API documentation; not yet exercised against the live API (needs a paid key), so
    check the first run's output."""
    BASE = "https://api.apollo.io/api/v1"
    BATCH = 10  # the most people one enrichment call accepts

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.key = settings.apollo_key
        self.client = client or httpx.Client(timeout=30)

    @staticmethod
    def _range(min_size: int | None, max_size: int | None) -> str | None:
        if min_size is None and max_size is None:
            return None
        return f"{min_size or 1},{max_size or 100000}"

    def _post(self, path: str, **kw) -> dict:
        resp = self.client.post(f"{self.BASE}/{path}", headers={"X-Api-Key": self.key, "Cache-Control": "no-cache"}, **kw)
        if resp.status_code == 401:
            raise RuntimeError("Apollo rejected the API key (401)")
        if resp.status_code == 403:
            raise RuntimeError("the Apollo key or plan does not allow this request (403)")
        if resp.status_code == 429:
            raise RuntimeError("Apollo rate limit reached (429)")
        resp.raise_for_status()
        return resp.json()

    def find(self, icp: ICP, limit: int) -> Iterable[Candidate]:
        """Searches now; unlocks addresses in small batches while the caller iterates, so that credits go only to leads that are used."""
        if not self.key:
            raise RuntimeError("APOLLO_API_KEY is not set")
        params: dict = {"page": 1, "per_page": min(max(limit * 3, 10), 100), "contact_email_status[]": ["verified"]}
        if icp.titles:
            params["person_titles[]"] = icp.titles
        rng = self._range(icp.min_size, icp.max_size)
        if rng:
            params["organization_num_employees_ranges[]"] = [rng]
        if icp.industry:
            params["q_keywords"] = icp.industry
        people = self._post("mixed_people/api_search", params=params).get("people") or []
        ids = [str(p["id"]) for p in people if p.get("id") and p.get("has_email") is not False][:limit]
        return self._unlock(ids, min(max(icp.wanted, 1), self.BATCH))

    def _unlock(self, ids: list[str], batch: int) -> Iterator[Candidate]:
        for start in range(0, len(ids), batch):
            data = self._post("people/bulk_match", json={"details": [{"id": i} for i in ids[start:start + batch]]})
            for p in data.get("matches") or []:
                c = self._candidate(p) if p else None
                if c:
                    yield c

    @staticmethod
    def _candidate(p: dict) -> Candidate | None:
        org = p.get("organization") or {}
        email = p.get("email") or ""
        website = org.get("website_url") or ""
        domain = org.get("primary_domain") or (urlsplit(website if "//" in website else "//" + website).hostname or "").removeprefix("www.")
        if not email or not domain:
            return None
        return Candidate(source="apollo", external_id=str(p.get("id", "")), first_name=p.get("first_name") or "",
                         last_name=p.get("last_name") or "", title=p.get("title") or "", email=email,
                         company_name=org.get("name") or domain, company_domain=domain,
                         company_size=org.get("estimated_num_employees"), industry=org.get("industry") or "")


def make_source(settings: Settings) -> LeadSource:
    if settings.demo_mode or not settings.apollo_key:
        return SampleSource()
    return ApolloSource(settings)
