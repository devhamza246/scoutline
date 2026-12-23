"""Orchestration: ICP -> leads (deduplicated, compliant) -> per-lead research -> draft -> check -> approval queue.

Every step is recorded in the events table (the CRM activity log) and the per-lead time and cost are stored, so the
"under 60 s and under $0.10 per lead" targets are measured, not asserted.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

from .agents.draft import draft as write_draft
from .agents.research import MIN_FACTS, research
from .agents.verify import check_draft
from .config import Settings
from .db import DB, j
from .llm import LLM, BudgetExceeded, LLMError, LLMNotConfigured, Meter, MeteredLLM
from .sending import is_suppressed
from .sources import ICP, LeadSource, business_email_problem
from .web import Web


log = logging.getLogger(__name__)
STUCK_AFTER_MIN = 10  # well past the 4-minute task limit
MAX_ATTEMPTS = 3


def recently_contacted(db: DB, company_domain: str, days: int) -> bool:
    row = db.one("SELECT 1 FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE lower(l.company_domain) = lower(%s) "
                 "AND d.status = 'sent' AND d.provider IS DISTINCT FROM 'dry-run' AND d.sent_at > now() - make_interval(days => %s) LIMIT 1", (company_domain, days))
    return row is not None


def create_icp(db: DB, icp: ICP, workspace: str = "") -> int:
    row = db.insert("INSERT INTO icps (name, industry, min_size, max_size, titles, offer, wanted, workspace) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                    (icp.name, icp.industry, icp.min_size, icp.max_size, icp.titles, icp.offer, icp.wanted, workspace))
    db.event("icp_created", workspace=workspace, name=icp.name, wanted=icp.wanted, icp_id=row["id"])
    return row["id"]


def store_candidates(db: DB, settings: Settings, icp_id: int, candidates, limit: int) -> tuple[list[int], list[dict]]:
    """The compliance gate every lead source passes through: business email, suppression list, company cooldown, duplicates.
    Returns (new lead ids, rejections [{email, reason}]). Every rejection is also logged as an event."""
    new_ids: list[int] = []
    rejected: list[dict] = []
    seen_before: list = []
    workspace = db.one("SELECT workspace FROM icps WHERE id = %s", (icp_id,))["workspace"]

    def reject(email: str, reason: str) -> None:
        rejected.append({"email": email, "reason": reason})
        db.event("lead_rejected", workspace=workspace, reason=reason, email=email, icp_id=icp_id)

    for c in candidates:
        if len(new_ids) >= limit:
            break
        problem = business_email_problem(c.email)
        if problem:
            reject(c.email, problem)
            continue
        sup = is_suppressed(db, c.email, workspace)
        if sup:
            reject(c.email, f"suppressed: {sup}")
            continue
        if recently_contacted(db, c.company_domain, settings.per_domain_cooldown_days):
            reject(c.email, "company contacted recently")
            continue
        row = db.insert(
            "INSERT INTO leads (icp_id, source, external_id, first_name, last_name, title, email, email_domain, company_name, "
            "company_domain, company_size, industry, workspace) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (workspace, lower(email)) DO NOTHING RETURNING id",
            (icp_id, c.source, c.external_id, c.first_name, c.last_name, c.title, c.email.lower(), c.email_domain,
             c.company_name, c.company_domain.lower(), c.company_size, c.industry, workspace))
        if row is None:
            seen_before.append(c)
            continue
        new_ids.append(row["id"])
        db.event("lead_added", lead_id=row["id"], source=c.source, company=c.company_name, icp_id=icp_id)
    for c in seen_before:
        lead_id = _reuse_sample(db, icp_id, c, workspace) if settings.demo_mode and len(new_ids) < limit else None
        if lead_id:
            new_ids.append(lead_id)
        else:
            reject(c.email, "duplicate (already in the database)")
    return new_ids, rejected


def _reuse_sample(db: DB, icp_id: int, c, workspace: str) -> int | None:
    """Sandbox only: there are few fictional leads, so a finished sample lead is researched again for the new
    search. Drafts it already has stay as they are."""
    if c.source != "sample":
        return None
    with db.tx() as t:
        row = t.one("UPDATE leads SET icp_id = %s, status = 'new', error = NULL WHERE workspace = %s AND lower(email) = lower(%s) AND source = 'sample' "
                    "AND status IN ('drafted', 'failed', 'skipped') RETURNING id", (icp_id, workspace, c.email))
        if row:
            t.event("lead_added", lead_id=row["id"], source=c.source, company=c.company_name, icp_id=icp_id, reused=True)
    return row["id"] if row else None


def source_leads(db: DB, settings: Settings, icp_id: int, source: LeadSource) -> list[int]:
    """Find candidates, drop anything non-compliant or duplicate, store up to `wanted` leads. Returns the new lead ids."""
    icp_row = db.one("SELECT * FROM icps WHERE id = %s", (icp_id,))
    icp = ICP(name=icp_row["name"], industry=icp_row["industry"], min_size=icp_row["min_size"], max_size=icp_row["max_size"],
              titles=list(icp_row["titles"]), offer=icp_row["offer"], wanted=icp_row["wanted"])
    wanted = min(icp.wanted, settings.max_leads_per_icp)
    if not db.run("UPDATE icps SET status = 'running' WHERE id = %s AND status = 'queued'", (icp_id,)):
        return []  # delivered twice: another worker has it
    try:
        new_ids, _rejected = store_candidates(db, settings, icp_id, source.find(icp, wanted * 3), wanted)  # over-fetch: some get dropped
        db.run("UPDATE icps SET found = %s, status = 'done' WHERE id = %s", (len(new_ids), icp_id))
    except Exception as exc:
        db.run("UPDATE icps SET status = 'failed', error = %s WHERE id = %s", (str(exc)[:300], icp_id))
        db.event("icp_failed", workspace=icp_row["workspace"], error=str(exc)[:300], icp_id=icp_id)
        raise
    return new_ids


def process_lead(db: DB, settings: Settings, lead_id: int, llm: LLM | None, web: Web) -> str:
    """Research, draft and check one lead. Returns the final lead status."""
    lead = db.one("SELECT l.*, i.offer FROM leads l LEFT JOIN icps i ON i.id = l.icp_id WHERE l.id = %s", (lead_id,))
    if lead is None:
        return "missing"
    with db.tx() as t:  # claim it: a job can be delivered twice, and two workers must not research the same lead
        if not t.run("UPDATE leads SET status = 'researching', error = NULL WHERE id = %s AND status IN ('new', 'failed')", (lead_id,)):
            return lead["status"]
        t.event("research_started", lead_id=lead_id)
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
        result = check_draft(d, brief.facts, lead, lead["offer"] or "", mllm)
        draft_ms = int((time.perf_counter() - t1) * 1000)
        row = db.insert("INSERT INTO drafts (lead_id, subject, body, claims, checks) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                        (lead_id, d["subject"], d["body"], j(d["claims"]), j(result)))
        _finish(db, lead_id, "drafted", None, started, research_ms, draft_ms, meter)
        db.event("drafted", lead_id=lead_id, draft_id=row["id"], passed=result["passed"], blocking=result["blocking"],
                 warnings=result["warnings"], cost_usd=round(meter.cost, 5))
        return "drafted"
    except (LLMError, BudgetExceeded) as exc:
        log.warning("lead %s failed: %s", lead_id, exc)
        _finish(db, lead_id, "failed", str(exc)[:300], started, None, None, meter)
        db.event("lead_failed", lead_id=lead_id, error=str(exc)[:300])
        return "failed"
    except Exception as exc:  # never let one lead take down the batch
        log.exception("lead %s failed", lead_id)
        _finish(db, lead_id, "failed", f"{exc.__class__.__name__}: {exc}"[:300], started, None, None, meter)
        db.event("lead_failed", lead_id=lead_id, error=f"{exc.__class__.__name__}: {exc}"[:300])
        return "failed"


def _finish(db: DB, lead_id: int, status: str, error: str | None, started: float, research_ms: int | None,
            draft_ms: int | None, meter: Meter) -> None:
    db.run("UPDATE leads SET status = %s, error = %s, research_ms = %s, draft_ms = %s, total_ms = %s, cost_usd = %s, "
           "input_tokens = %s, output_tokens = %s WHERE id = %s",
           (status, error, research_ms, draft_ms, int((time.perf_counter() - started) * 1000), round(meter.cost, 5),
            meter.input_tokens, meter.output_tokens, lead_id))


def recover_stuck(db: DB, after_min: int = STUCK_AFTER_MIN) -> dict:
    """Find work that a crash, a kill or a lost job left behind. Returns the lead and search ids to queue again, and how many
    interrupted sends were handed to a person (they are never re-sent automatically: the provider may have accepted them)."""
    out: dict = {"leads": [], "icps": [], "drafts": 0}
    with db.tx() as t:
        stale = t.all("SELECT l.id, l.status, (SELECT COUNT(*) FROM events e WHERE e.lead_id = l.id AND e.kind = 'research_started') AS attempts "
                      "FROM leads l WHERE l.status IN ('new', 'researching') AND l.created_at < now() - make_interval(mins => %s) "
                      "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.lead_id = l.id AND e.at > now() - make_interval(mins => %s)) "
                      "FOR UPDATE OF l SKIP LOCKED", (after_min, after_min))
        for lead in stale:
            if lead["attempts"] >= MAX_ATTEMPTS:
                t.run("UPDATE leads SET status = 'failed', error = %s WHERE id = %s", (f"interrupted {lead['attempts']} times; giving up", lead["id"]))
                t.event("lead_failed", lead_id=lead["id"], error="interrupted too often")
            else:
                t.run("UPDATE leads SET status = 'new' WHERE id = %s", (lead["id"],))
                t.event("lead_requeued", lead_id=lead["id"])
                out["leads"].append(lead["id"])
        out["icps"] = [r["id"] for r in t.all("SELECT id FROM icps WHERE status = 'queued' AND created_at < now() - make_interval(mins => %s)", (after_min,))]
        t.run("UPDATE icps SET status = 'failed', error = 'the search was interrupted; please run it again' "
              "WHERE status = 'running' AND created_at < now() - make_interval(mins => %s)", (after_min * 3,))
        for d in t.all("SELECT d.id, d.lead_id FROM drafts d WHERE d.status = 'sending' AND NOT EXISTS (SELECT 1 FROM events e WHERE e.draft_id = d.id "
                       "AND e.at > now() - make_interval(mins => %s)) FOR UPDATE OF d SKIP LOCKED", (after_min,)):
            error = "interrupted while sending; it may have been delivered, so check the mail provider before you retry"
            t.run("UPDATE drafts SET status = 'failed', error = %s WHERE id = %s", (error, d["id"]))
            t.event("send_failed", lead_id=d["lead_id"], draft_id=d["id"], error=error)
            out["drafts"] += 1
    return out


def retry_lead(db: DB, lead_id: int) -> bool:
    """Put a failed or skipped lead back to 'new'. False if it is in any other state."""
    with db.tx() as t:
        ok = t.run("UPDATE leads SET status = 'new', error = NULL WHERE id = %s AND status IN ('failed', 'skipped')", (lead_id,))
        if ok:
            t.event("lead_retried", lead_id=lead_id)
    return bool(ok)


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
