"""CSV lead import: a tolerant parser that turns an export from Apollo, LinkedIn Sales Navigator, a CRM or a spreadsheet into
candidates for the same compliance filters every other source goes through (business email, suppression, duplicates, cooldown).

Only import contacts you have a lawful basis to approach. Rows that cannot be used are returned with a reason, never silently dropped.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .sources import Candidate, FREE_MAIL

MAX_ROWS = 200
MAX_CHARS = 1_000_000
MAX_CELL = 500
csv.field_size_limit(MAX_CHARS)  # an oversized cell is rejected with its row below, not by an exception for the whole file
DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")

# normalised header (lower-case, letters and digits only) -> field
ALIASES: dict[str, str] = {}
for _field, _names in {
    "first_name": ("firstname", "first", "givenname", "forename"),
    "last_name": ("lastname", "last", "surname", "familyname"),
    "full_name": ("name", "fullname", "contactname", "contact", "person"),
    "title": ("title", "jobtitle", "position", "role", "jobposition"),
    "email": ("email", "emailaddress", "workemail", "businessemail", "email1", "primaryemail"),
    "company_name": ("company", "companyname", "organization", "organisation", "account", "accountname", "employer"),
    "company_domain": ("domain", "companydomain", "website", "url", "companywebsite", "websiteurl", "companyurl", "primarydomain"),
    "company_size": ("employees", "size", "companysize", "numberofemployees", "employeecount", "headcount", "employeesize"),
    "industry": ("industry", "sector", "vertical"),
}.items():
    for _n in _names:
        ALIASES[_n] = _field


@dataclass
class ParseResult:
    candidates: list[Candidate] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)   # [{row, email, reason}]
    total_rows: int = 0
    truncated: bool = False
    columns: dict[str, str] = field(default_factory=dict)  # field -> original header (what was recognised)


class CsvError(ValueError):
    """The file as a whole cannot be used (empty, no header, no email column...)."""


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def domain_of(value: str) -> str:
    v = (value or "").strip().lower()
    if not v:
        return ""
    if "://" not in v:
        v = "https://" + v
    try:
        host = (urlsplit(v).hostname or "").removeprefix("www.")
    except ValueError:  # e.g. an unclosed [ in the address
        return ""
    return host if DOMAIN_RE.match(host) else ""


def _size(value: str) -> int | None:
    m = re.search(r"\d[\d,\.]*", value or "")
    if not m:
        return None
    try:
        n = int(float(m.group(0).replace(",", "")))
    except ValueError:
        return None
    return n if 0 < n < 10_000_000 else None


def _sniff(text: str) -> str:
    head = text.split("\n", 1)[0]
    counts = {d: head.count(d) for d in (",", ";", "\t")}
    best = max(counts, key=counts.get)
    return best if counts[best] > 0 else ","


def parse_csv(text: str, max_rows: int = MAX_ROWS) -> ParseResult:
    if not text or not text.strip():
        raise CsvError("the file is empty")
    if len(text) > MAX_CHARS:
        raise CsvError(f"the file is larger than {MAX_CHARS // 1000} KB; split it into smaller files")
    text = text.lstrip("﻿")
    reader = csv.reader(io.StringIO(text), delimiter=_sniff(text))
    try:
        header = next(reader)
    except StopIteration:
        raise CsvError("the file is empty") from None
    columns: dict[str, int] = {}
    for i, h in enumerate(header):
        f = ALIASES.get(_norm(h))
        if f and f not in columns:
            columns[f] = i
    if "email" not in columns:
        raise CsvError("no email column found (expected a header such as 'Email' or 'Work Email'); columns seen: "
                       + ", ".join(h.strip() for h in header[:12] if h.strip()))
    if "company_name" not in columns and "company_domain" not in columns:
        raise CsvError("no company column found (expected a header such as 'Company' or 'Website')")

    result = ParseResult(columns={f: header[i].strip() for f, i in columns.items()})
    seen: set[str] = set()

    def cell(row: list[str], f: str) -> str:
        i = columns.get(f)
        return row[i].strip() if i is not None and i < len(row) else ""

    for line_no, row in enumerate(reader, start=2):
        if not any(c.strip() for c in row):
            continue
        result.total_rows += 1
        if len(result.candidates) + len(result.rejected) >= max_rows:
            result.truncated = True
            continue
        email = cell(row, "email").lower()[:MAX_CELL]
        reject = lambda why: result.rejected.append({"row": line_no, "email": email, "reason": why})  # noqa: E731
        if any(len(cell(row, f)) > MAX_CELL for f in columns):
            reject(f"a value is too long (over {MAX_CELL} characters)")
            continue
        if not email:
            reject("no email address")
            continue
        if email in seen:
            reject("duplicate row in this file")
            continue
        seen.add(email)
        first, last = cell(row, "first_name"), cell(row, "last_name")
        if not first and not last and cell(row, "full_name"):
            first, _, last = cell(row, "full_name").partition(" ")
        domain = domain_of(cell(row, "company_domain"))
        email_domain = email.rsplit("@", 1)[-1] if "@" in email else ""
        if not domain and email_domain and email_domain not in FREE_MAIL:
            domain = email_domain  # a work address names the company's domain
        if not domain:
            reject("no company website or work-email domain to research")
            continue
        company = cell(row, "company_name") or domain
        result.candidates.append(Candidate(
            source="csv", external_id=f"row{line_no}", first_name=first, last_name=last, title=cell(row, "title"), email=email,
            company_name=company, company_domain=domain, company_size=_size(cell(row, "company_size")), industry=cell(row, "industry")))
    if not result.candidates and not result.rejected:
        raise CsvError("the file has a header but no data rows")
    return result
