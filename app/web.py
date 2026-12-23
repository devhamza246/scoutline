"""Web access for the research agent: a hardened fetcher (SSRF guard, robots.txt, size/time limits), a news search, and an
offline sample web. The agent never sees a raw HTTP client; it only gets `Web.fetch` and `Web.news`.

Addresses are validated before each request and after every redirect, and the connection goes to the validated address itself, so a
DNS answer that changes in between (DNS rebinding) has no effect.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib import robotparser
from urllib.parse import quote_plus, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import sample_world
from .config import Settings

MAX_BYTES = 1_500_000
MAX_REDIRECTS = 3
TEXT_LIMIT = 9000
MAX_SECONDS = 30  # for one page, all redirects included; the per-read timeout alone lets a slow drip run for hours
ROBOTS_TTL_S = 3600


class FetchError(Exception):
    pass


@dataclass
class Page:
    url: str
    title: str
    text: str
    links: list[str] = field(default_factory=list)


@dataclass
class NewsItem:
    title: str
    url: str
    date: str
    source: str
    snippet: str = ""

    def as_text(self) -> str:
        return f"{self.title} - {self.source} ({self.date}). {self.snippet}".strip()


class Web(Protocol):
    def fetch(self, url: str) -> Page: ...
    def news(self, query: str, limit: int = 5) -> list[NewsItem]: ...


def normalize(text: str) -> str:
    """Lower-case, collapse whitespace, unify quotes and dashes: used to verify that a quote really occurs in a page."""
    t = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    t = t.replace("–", "-").replace("—", "-").replace(" ", " ")
    return re.sub(r"\s+", " ", t).strip().lower()


def html_to_page(url: str, html: str) -> Page:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "form"]):
        tag.decompose()
    title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
    host = (urlsplit(url).hostname or "").lower()
    links: list[str] = []
    for a in soup.find_all("a", href=True):
        absolute = urljoin(url, a["href"]).split("#")[0]
        if (urlsplit(absolute).hostname or "").lower() == host and absolute not in links and absolute.startswith("http"):
            links.append(absolute)
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    return Page(url=url, title=title, text=text[:TEXT_LIMIT], links=links[:15])


def _ip_ok(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def check_url(url: str) -> list[str]:
    """Return the addresses to connect to if the URL is fetchable by policy, else raise FetchError."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchError("only http and https URLs can be fetched")
    host = (parts.hostname or "").lower()
    if not host or "@" in (parts.netloc or ""):
        raise FetchError("the URL has no valid host")
    if parts.port not in (None, 80, 443):
        raise FetchError("only the default web ports are allowed")
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise FetchError(f"the host could not be resolved ({host})") from exc
    if not infos or not all(_ip_ok(i[4][0]) for i in infos):
        raise FetchError("the host resolves to a non-public address, which is not allowed")
    return list(dict.fromkeys(i[4][0] for i in infos))


class LiveWeb:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.s, self._transport = settings, transport
        self._robots: dict[str, tuple[float, robotparser.RobotFileParser | None]] = {}
        self._last_hit: dict[str, float] = {}

    def _get(self, url: str, robots: bool = False) -> httpx.Response:
        """GET with redirects. With `robots`, every URL on the way must be allowed by its own site's robots.txt."""
        deadline = time.monotonic() + MAX_SECONDS
        for _ in range(MAX_REDIRECTS + 1):
            addresses = check_url(url)
            if robots and not self._allowed_by_robots(url):
                raise FetchError("robots.txt disallows fetching this page")
            host = urlsplit(url).hostname or ""
            wait = 1.0 - (time.monotonic() - self._last_hit.get(host, float("-inf")))
            if wait > 0:
                time.sleep(wait)  # at most one request per second per host
            self._last_hit[host] = time.monotonic()
            resp = self._request(url, host, addresses, deadline)
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                url = urljoin(url, resp.headers["location"])
                continue
            resp.extensions["final_url"] = url
            return resp
        raise FetchError("too many redirects")

    def _request(self, url: str, host: str, addresses: list[str], deadline: float) -> httpx.Response:
        """One request, sent to an address that `check_url` approved. The name is still used for the Host header and the certificate."""
        headers = {"User-Agent": self.s.user_agent, "Accept": "text/html,application/xhtml+xml,text/plain,application/xml;q=0.9",
                   "Host": urlsplit(url).netloc}
        with httpx.Client(timeout=self.s.fetch_timeout_s, follow_redirects=False, headers=headers, transport=self._transport) as client:
            for n, ip in enumerate(addresses, 1):
                try:
                    with client.stream("GET", httpx.URL(url).copy_with(host=ip), extensions={"sni_hostname": host}) as resp:
                        chunks, size = [], 0
                        for chunk in resp.iter_bytes():
                            size += len(chunk)
                            if size > MAX_BYTES:
                                raise FetchError("the page is too large")
                            if time.monotonic() > deadline:
                                raise FetchError("the page took too long")
                            chunks.append(chunk)
                        resp._content = b"".join(chunks)  # noqa: SLF001 (httpx has no public setter)
                        return resp
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if n == len(addresses) or time.monotonic() > deadline:
                        raise
        raise FetchError("the host has no usable address")

    def _allowed_by_robots(self, url: str) -> bool:
        """A site without a robots.txt (4xx) allows everything; one that cannot be read right now allows nothing (RFC 9309)."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        read_at, rp = self._robots.get(origin, (float("-inf"), None))
        if time.monotonic() - read_at > ROBOTS_TTL_S:
            try:
                r = self._get(origin + "/robots.txt")
            except (FetchError, httpx.HTTPError) as exc:
                raise FetchError(f"robots.txt could not be read ({exc.__class__.__name__}), so the page was not fetched") from exc
            if r.status_code >= 500:
                raise FetchError(f"robots.txt could not be read (the server returned {r.status_code}), so the page was not fetched")
            rp = None
            if r.status_code == 200 and "text" in r.headers.get("content-type", "text"):
                rp = robotparser.RobotFileParser()
                rp.parse(r.text.splitlines())
            self._robots[origin] = (time.monotonic(), rp)
        return rp is None or rp.can_fetch(self.s.user_agent, url)

    def fetch(self, url: str) -> Page:
        try:
            resp = self._get(url, robots=True)
        except httpx.HTTPError as exc:
            raise FetchError(f"request failed: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise FetchError(f"the server returned {resp.status_code}")
        ctype = resp.headers.get("content-type", "")
        if "html" not in ctype and "text/plain" not in ctype:
            raise FetchError(f"unsupported content type: {ctype.split(';')[0] or 'unknown'}")
        return html_to_page(str(resp.extensions.get("final_url", url)), resp.text)

    def news(self, query: str, limit: int = 5) -> list[NewsItem]:
        url = f"https://news.google.com/rss/search?q={quote_plus(query + ' when:90d')}&hl=en-US&gl=US&ceid=US:en"
        try:
            r = self._get(url)
            root = ET.fromstring(r.content)
        except (FetchError, httpx.HTTPError, ET.ParseError):
            return []
        items: list[NewsItem] = []
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            pub = it.findtext("pubDate") or ""
            try:
                date = parsedate_to_datetime(pub).date().isoformat()
            except (TypeError, ValueError):
                date = ""
            src = (it.findtext("source") or "").strip() or "Google News"
            if title and link:
                items.append(NewsItem(title=title, url=link, date=date, source=src))
            if len(items) >= limit:
                break
        return items


class SampleWeb:
    """Offline: serves the fictional `.example` companies; refuses everything else."""

    def fetch(self, url: str) -> Page:
        host = (urlsplit(url).hostname or "").lower()
        if not host.endswith(sample_world.SAMPLE_HOST_SUFFIX):
            raise FetchError("the sandbox can only fetch sample pages")
        status, _ctype, body = sample_world.fetch(url)
        if status >= 400:
            raise FetchError(f"the server returned {status}")
        return html_to_page(url, body)

    def news(self, query: str, limit: int = 5) -> list[NewsItem]:
        return [NewsItem(title=r["title"], url=r["url"], date=r["date"], source=r["source"], snippet=r["snippet"])
                for r in sample_world.search_news(query, limit)]


def make_web(settings: Settings) -> Web:
    return SampleWeb() if settings.demo_mode else LiveWeb(settings)
