"""Checker: deterministic rules that flag unverifiable claims and spammy phrasing before a human ever sees the draft.

Severity: "block" = the draft must not be approved without an explicit override; "warn" = shown to the reviewer.
The most important rule is coverage: any sentence that makes a claim about the prospect must map to a recorded, sourced fact.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from ..web import normalize

SPAM_PHRASES = [
    "act now", "limited time", "100% free", "free money", "guarantee", "guaranteed", "risk-free", "risk free", "click here",
    "no obligation", "make money", "winner", "urgent", "buy now", "exclusive deal", "once in a lifetime", "dear friend",
    "congratulations", "double your", "earn extra", "special promotion", "order now", "cash bonus", "this is not spam",
    "$$$", "!!!", "no cost", "lowest price", "amazing deal", "miracle",
]
FALSE_FAMILIARITY = re.compile(r"\b(as we discussed|per our (call|conversation|chat)|following up on our|we spoke|we met|great (speaking|meeting) "
                               r"with you|as promised|our last (call|conversation))\b", re.I)
PLACEHOLDER = re.compile(r"\[[^\]]{1,40}\]|\{\{.*?\}\}|<[^>]{1,40}>|\bXXX+\b|\blorem ipsum\b", re.I)
CLAIM_WORDS = re.compile(r"\b(launch\w*|open\w*|rais\w*|hir\w*|expand\w*|partner\w*|announc\w*|acqui\w*|won|win|publish\w*|"
                         r"customers?|clients?|founded|headquarter\w*|employees|growing|grew|growth|funding|series [abc])\b", re.I)
URL_RE = re.compile(r"https?://|www\.|\b[a-z0-9\-]+\.(com|io|net|org|co|ai|dev)\b", re.I)
NUM_RE = re.compile(r"\d[\d,.]*")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


@dataclass
class Flag:
    code: str
    severity: str  # block | warn
    message: str


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE_SPLIT.split(re.sub(r"\s+", " ", text.strip())) if s.strip()]


def _nums(text: str) -> set[str]:
    return {n.strip(".,").replace(",", "") for n in NUM_RE.findall(text) if re.search(r"\d", n)}


def check(subject: str, body: str, claims: list[dict], facts: list[dict], lead: dict, offer: str = "") -> dict:
    flags: list[Flag] = []
    add = lambda code, sev, msg: flags.append(Flag(code, sev, msg))  # noqa: E731
    fact_ids = {f["id"] for f in facts}
    body_n, subject_n = normalize(body), normalize(subject)

    # --- subject ---------------------------------------------------------------------------------------------
    if not 3 <= len(subject) <= 70:
        add("subject_length", "warn", f"subject is {len(subject)} characters (aim for 3 to 70)")
    if re.match(r"\s*(re|fwd?)\s*:", subject, re.I):
        add("deceptive_subject", "block", "the subject pretends to be a reply or forward")
    if subject.isupper() and len(subject) > 6:
        add("subject_caps", "warn", "the subject is all capitals")

    # --- body shape --------------------------------------------------------------------------------------------
    words = len(body.split())
    if words < 35:
        add("too_short", "warn", f"only {words} words")
    if words > 160:
        add("too_long", "warn", f"{words} words; cold emails work best under 120")
    if PLACEHOLDER.search(subject + " " + body):
        add("placeholder", "block", "contains a template placeholder such as [Name] or {{company}}")
    if lead.get("first_name") and lead["first_name"].lower() not in body_n.split("\n")[0].lower() + " " + body_n[:80]:
        add("no_salutation", "warn", f"does not greet {lead['first_name']} by name")
    if "?" not in body:
        add("no_cta", "warn", "no question or clear next step")
    if body.count("!") + subject.count("!") > 1:
        add("exclamations", "warn", "more than one exclamation mark")
    caps = [w for w in re.findall(r"\b[A-Z]{4,}\b", body) if w not in ("CRM", "SaaS", "B2B", "API", "SMS")]
    if len(caps) >= 2:
        add("shouting", "warn", f"words in capitals: {', '.join(caps[:3])}")
    if URL_RE.search(body):
        add("link_in_body", "warn", "contains a link or domain; links hurt deliverability (the opt-out link is added automatically)")
    if FALSE_FAMILIARITY.search(body):
        add("false_familiarity", "block", "implies a previous conversation or relationship that does not exist")

    # --- spam phrasing -----------------------------------------------------------------------------------------
    hits = [p for p in SPAM_PHRASES if p in body_n or p in subject_n]
    if hits:
        add("spam_phrases", "block" if len(hits) >= 2 else "warn", f"spammy phrasing: {', '.join(hits[:4])}")

    # --- claims: every claim about the prospect must trace to a recorded fact ----------------------------------------
    covered_sentences: set[str] = set()
    for c in claims:
        ids = c.get("fact_ids") or []
        unknown = [i for i in ids if i not in fact_ids]
        if not ids:
            add("claim_without_source", "block", f"claim has no source fact: \"{c.get('sentence', '')[:80]}\"")
        if unknown:
            add("unknown_fact", "block", f"claim cites a fact that does not exist ({', '.join(unknown)})")
        sent_n = normalize(c.get("sentence", ""))
        if sent_n and sent_n not in body_n:
            add("claim_not_in_body", "warn", f"claimed sentence is not in the email: \"{c.get('sentence', '')[:60]}\"")
        if sent_n and ids and not unknown:
            covered_sentences.add(sent_n)
    company = normalize(lead.get("company_name", ""))
    for s in sentences(body):
        sn = normalize(s)
        if any(sn == cs or sn in cs or cs in sn for cs in covered_sentences):
            continue
        about_prospect = bool(company and company in sn) or bool(CLAIM_WORDS.search(s)) or bool(re.search(r"\d", s))
        if about_prospect and not _restates_offer(s, offer):
            add("unsourced_claim", "block", f"sentence makes a claim with no sourced fact: \"{s[:90]}\"")

    # --- numbers must be traceable --------------------------------------------------------------------------------
    allowed = set()
    for f in facts:
        allowed |= _nums(f["quote"]) | _nums(f["statement"])
    allowed |= _nums(offer) | _nums(str(lead.get("company_size") or ""))
    allowed |= {"15", "20", "30", "10", "5", "1", "2", "3"}  # call lengths and small counts in our own wording
    stray = _nums(body) - allowed
    if stray:
        add("untraceable_number", "block", f"numbers not found in any source fact: {', '.join(sorted(stray))}")

    blocking = [f for f in flags if f.severity == "block"]
    return {"passed": not blocking, "flags": [asdict(f) for f in flags], "blocking": len(blocking), "warnings": len(flags) - len(blocking)}


def _restates_offer(sentence: str, offer: str) -> bool:
    """True if the sentence is mostly our own offer wording (so it is about us, not a claim about the prospect)."""
    words = [w for w in re.findall(r"[a-z0-9']+", normalize(sentence)) if len(w) > 3]
    offer_words = set(re.findall(r"[a-z0-9']+", normalize(offer)))
    if len(words) < 4 or not offer_words:
        return False
    return sum(w in offer_words for w in words) / len(words) >= 0.6
