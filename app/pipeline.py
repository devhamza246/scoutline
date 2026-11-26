"""Orchestration: ICP -> leads (deduplicated, compliant) -> per-lead research -> draft -> check -> approval queue.

Every step is recorded in the events table (the CRM activity log) and the per-lead time and cost are stored, so the
"under 60 s and under $0.10 per lead" targets are measured, not asserted.
"""
from __future__ import annotations

import time
from typing import Callable

from .agents import checker
from .agents.draft import draft as write_draft
from .agents.research import MIN_FACTS, research
from .config import Settings
from .db import DB, j
from .llm import LLM, BudgetExceeded, LLMError, LLMNotConfigured, Meter, MeteredLLM
from .sources import ICP, LeadSource, business_email_problem
from .web import Web


def is_suppressed(db: DB, email: str) -> str | None:
    domain = email.rsplit("@", 1)[-1].lower()
    row = db.one("SELECT reason FROM suppressions WHERE lower(email) = lower(%s) OR lower(domain) = %s LIMIT 1", (email, domain))
    return row["reason"] if row else None


def recently_contacted(db: DB, company_domain: str, days: int) -> bool:
    row = db.one("SELECT 1 FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE lower(l.company_domain) = lower(%s) "
                 "AND d.status IN ('sent', 'sending') AND d.sent_at > now() - make_interval(days => %s) LIMIT 1", (company_domain, days))
    return row is not None


def create_icp(db: DB, icp: ICP) -> int:
    row = db.insert("INSERT INTO icps (name, industry, min_size, max_size, titles, offer, wanted) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                    (icp.name, icp.industry, icp.min_size, icp.max_size, icp.titles, icp.offer, icp.wanted))
    db.event("icp_created", name=icp.name, wanted=icp.wanted, icp_id=row["id"])
    return row["id"]


def store_candidates(db: DB, settings: Settings, icp_id: int, candidates, limit: int) -> tuple[list[int], list[dict]]:
    """The compliance gate every lead source passes through: business email, suppression list, company cooldown, duplicates.
    Returns (new lead ids, rejections [{email, reason}]). Every rejection is also logged as an event."""
    new_ids: list[int] = []
    rejected: list[dict] = []

    def reject(email: str, reason: str) -> None:
        rejected.append({"email": email, "reason": reason})
        db.event("lead_rejected", reason=reason, email=email, icp_id=icp_id)

    for c in candidates:
        if len(new_ids) >= limit:
            break
        problem = business_email_problem(c.email)
        if problem:
            reject(c.email, problem)
            continue
        sup = is_suppressed(db, c.email)
        if sup:
            reject(c.email, f"suppressed: {sup}")
            continue
        if recently_contacted(db, c.company_domain, settings.per_domain_cooldown_days):
            reject(c.email, "company contacted recently")
            continue
        row = db.insert(
            "INSERT INTO leads (icp_id, source, external_id, first_name, last_name, title, email, email_domain, company_name, "
            "company_domain, company_size, industry) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (lower(email)) DO NOTHING RETURNING id",
            (icp_id, c.source, c.external_id, c.first_name, c.last_name, c.title, c.email.lower(), c.email_domain,
             c.company_name, c.company_domain.lower(), c.company_size, c.industry))
        if row is None:
            reject(c.email, "duplicate (already in the database)")
            continue
        new_ids.append(row["id"])
        db.event("lead_added", lead_id=row["id"], source=c.source, company=c.company_name, icp_id=icp_id)
    return new_ids, rejected


def source_leads(db: DB, settings: Settings, icp_id: int, source: LeadSource) -> list[int]:
    """Find candidates, drop anything non-compliant or duplicate, store up to `wanted` leads. Returns the new lead ids."""
    icp_row = db.one("SELECT * FROM icps WHERE id = %s", (icp_id,))
    icp = ICP(name=icp_row["name"], industry=icp_row["industry"], min_size=icp_row["min_size"], max_size=icp_row["max_size"],
              titles=list(icp_row["titles"]), offer=icp_row["offer"], wanted=icp_row["wanted"])
    wanted = min(icp.wanted, settings.max_leads_per_icp)
    db.run("UPDATE icps SET status = 'running' WHERE id = %s", (icp_id,))
    try:
        new_ids, _rejected = store_candidates(db, settings, icp_id, source.find(icp, wanted * 3), wanted)  # over-fetch: some get dropped
        db.run("UPDATE icps SET found = %s, status = 'done' WHERE id = %s", (len(new_ids), icp_id))
    except Exception as exc:
        db.run("UPDATE icps SET status = 'failed', error = %s WHERE id = %s", (str(exc)[:300], icp_id))
        db.event("icp_failed", error=str(exc)[:300], icp_id=icp_id)
        raise
    return new_ids


def process_lead(db: DB, settings: Settings, lead_id: int, llm: LLM | None, web: Web) -> str:
    """Research, draft and check one lead. Returns the final lead status."""
    lead = db.one("SELECT l.*, i.offer FROM leads l LEFT JOIN icps i ON i.id = l.icp_id WHERE l.id = %s", (lead_id,))
    if lead is None:
        return "missing"
    if lead["status"] not in ("new", "failed"):
        return lead["status"]
    db.run("UPDATE leads SET status = 'researching', error = NULL WHERE id = %s", (lead_id,))
    started = time.perf_counter()
    meter = Meter(settings.max_cost_per_lead_usd)
    try:
        if llm is None:
            raise LLMNotConfigured("no language model is configured (set ANTHROPIC_API_KEY)")
        mllm = MeteredLLM(llm, meter)
        brief = research(lead, mllm, web)
        research_ms = int((time.perf_counter() - started) * 1000)
        db.run("INSERT INTO briefs (lead_id, facts, pages, tool_calls) VALUES (%s,%s,%s,%s) "
               "ON CONFLICT (lead_id) DO UPDATE SET facts = EXCLUDED.facts, pages = EXCLUDED.pages, tool_calls = EXCLUDED.tool_calls",
               (lead_id, j(brief.facts), j(brief.pages), brief.tool_calls))
        db.event("researched", lead_id=lead_id, facts=len(brief.facts), tool_calls=brief.tool_calls, ms=research_ms)
        if len(brief.facts) < MIN_FACTS:
            reason = "fewer than 2 verifiable facts; not drafting a generic email"
            _finish(db, lead_id, "skipped", reason, started, research_ms, None, meter)
            db.event("lead_skipped", lead_id=lead_id, reason=reason)
            return "skipped"
        t1 = time.perf_counter()
        sender = settings.from_name or "The Scoutline team"
        d = write_draft(lead, brief.facts, lead["offer"] or "", sender, mllm)
        result = checker.check(d["subject"], d["body"], d["claims"], brief.facts, lead, lead["offer"] or "")
        draft_ms = int((time.perf_counter() - t1) * 1000)
        row = db.insert("INSERT INTO drafts (lead_id, subject, body, claims, checks) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                        (lead_id, d["subject"], d["body"], j(d["claims"]), j(result)))
        _finish(db, lead_id, "drafted", None, started, research_ms, draft_ms, meter)
        db.event("drafted", lead_id=lead_id, draft_id=row["id"], passed=result["passed"], blocking=result["blocking"],
                 warnings=result["warnings"], cost_usd=round(meter.cost, 5))
        return "drafted"
    except (LLMError, BudgetExceeded) as exc:
        _finish(db, lead_id, "failed", str(exc)[:300], started, None, None, meter)
        db.event("lead_failed", lead_id=lead_id, error=str(exc)[:300])
        return "failed"
    except Exception as exc:  # never let one lead take down the batch
        _finish(db, lead_id, "failed", f"{exc.__class__.__name__}: {exc}"[:300], started, None, None, meter)
        db.event("lead_failed", lead_id=lead_id, error=f"{exc.__class__.__name__}: {exc}"[:300])
        return "failed"


def _finish(db: DB, lead_id: int, status: str, error: str | None, started: float, research_ms: int | None,
            draft_ms: int | None, meter: Meter) -> None:
    db.run("UPDATE leads SET status = %s, error = %s, research_ms = %s, draft_ms = %s, total_ms = %s, cost_usd = %s, "
           "input_tokens = %s, output_tokens = %s WHERE id = %s",
           (status, error, research_ms, draft_ms, int((time.perf_counter() - started) * 1000), round(meter.cost, 5),
            meter.input_tokens, meter.output_tokens, lead_id))


def run_icp_sync(db: DB, settings: Settings, icp_id: int, llm: LLM | None, web: Web, source: LeadSource,
                 enqueue: Callable[[int], None] | None = None) -> list[int]:
    """Source the leads, then process each (inline by default; pass `enqueue` to hand them to Celery)."""
    ids = source_leads(db, settings, icp_id, source)
    for lead_id in ids:
        if enqueue:
            enqueue(lead_id)
        else:
            process_lead(db, settings, lead_id, llm, web)
    return ids
