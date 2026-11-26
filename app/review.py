"""Human review: approve, edit or reject a draft, plus the measured statistics behind the success targets."""
from __future__ import annotations

from .agents import checker
from .db import DB, j


class ReviewError(Exception):
    pass


def _draft_with_context(db: DB, draft_id: int) -> dict:
    row = db.one("SELECT d.*, row_to_json(l.*) AS lead, b.facts FROM drafts d JOIN leads l ON l.id = d.lead_id "
                 "LEFT JOIN briefs b ON b.lead_id = d.lead_id WHERE d.id = %s", (draft_id,))
    if row is None:
        raise ReviewError("draft not found")
    return row


def approve(db: DB, draft_id: int, override: bool = False) -> dict:
    row = _draft_with_context(db, draft_id)
    if row["status"] != "pending":
        raise ReviewError(f"only pending drafts can be approved (this one is {row['status']})")
    if row["checks"].get("blocking", 0) and not override:
        raise ReviewError("the checker blocked this draft; fix it, or approve with an explicit override")
    db.run("UPDATE drafts SET status = 'approved', approved_at = now() WHERE id = %s AND status = 'pending'", (draft_id,))
    db.event("approved", lead_id=row["lead_id"], draft_id=draft_id, edited=row["edited"], override=bool(override and row["checks"].get("blocking")))
    return {"id": draft_id, "status": "approved"}


def reject(db: DB, draft_id: int, reason: str = "") -> dict:
    row = _draft_with_context(db, draft_id)
    if row["status"] != "pending":
        raise ReviewError(f"only pending drafts can be rejected (this one is {row['status']})")
    db.run("UPDATE drafts SET status = 'rejected', reject_reason = %s WHERE id = %s AND status = 'pending'", (reason[:300], draft_id))
    db.event("rejected", lead_id=row["lead_id"], draft_id=draft_id, reason=reason[:300])
    return {"id": draft_id, "status": "rejected"}


def edit(db: DB, draft_id: int, subject: str, body: str) -> dict:
    row = _draft_with_context(db, draft_id)
    if row["status"] != "pending":
        raise ReviewError(f"only pending drafts can be edited (this one is {row['status']})")
    subject, body = subject.strip(), body.strip()
    if not subject or not body:
        raise ReviewError("subject and body cannot be empty")
    lead = row["lead"]
    icp = db.one("SELECT offer FROM icps WHERE id = %s", (lead["icp_id"],)) or {"offer": ""}
    result = checker.check(subject, body, row["claims"], row["facts"] or [], lead, icp["offer"])
    changed = subject != row["subject"] or body != row["body"]
    db.run("UPDATE drafts SET subject = %s, body = %s, checks = %s, edited = edited OR %s, "
           "original_subject = COALESCE(original_subject, %s), original_body = COALESCE(original_body, %s) WHERE id = %s",
           (subject, body, j(result), changed, row["subject"], row["body"], draft_id))
    if changed:
        db.event("edited", lead_id=row["lead_id"], draft_id=draft_id, passed=result["passed"])
    return {"id": draft_id, "checks": result, "edited": changed or row["edited"]}


def stats(db: DB) -> dict:
    leads = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM leads GROUP BY status")}
    drafts = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM drafts GROUP BY status")}
    t = db.one("SELECT COUNT(*) AS n, COALESCE(AVG(total_ms), 0) AS avg_ms, COALESCE(percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms), 0) AS p50_ms, "
               "COALESCE(percentile_cont(0.95) WITHIN GROUP (ORDER BY total_ms), 0) AS p95_ms, COALESCE(AVG(cost_usd), 0) AS avg_cost, "
               "COALESCE(MAX(cost_usd), 0) AS max_cost, COALESCE(SUM(cost_usd), 0) AS total_cost, COALESCE(SUM(input_tokens), 0) AS tin, "
               "COALESCE(SUM(output_tokens), 0) AS tout FROM leads WHERE total_ms IS NOT NULL AND status IN ('drafted', 'skipped')")
    reviewed = db.one("SELECT COUNT(*) FILTER (WHERE status IN ('approved','sending','sent','suppressed','failed') AND NOT edited) AS approved_clean, "
                      "COUNT(*) FILTER (WHERE status IN ('approved','sending','sent','suppressed','failed') AND edited) AS approved_edited, "
                      "COUNT(*) FILTER (WHERE status = 'rejected') AS rejected FROM drafts")
    n_reviewed = reviewed["approved_clean"] + reviewed["approved_edited"] + reviewed["rejected"]
    flagged = db.one("SELECT COUNT(*) FILTER (WHERE (checks->>'passed')::boolean) AS clean, COUNT(*) FILTER (WHERE NOT (checks->>'passed')::boolean) AS blocked FROM drafts")
    return {
        "leads": leads, "drafts": drafts,
        "per_lead": {"measured": t["n"], "avg_seconds": round(float(t["avg_ms"]) / 1000, 2), "p50_seconds": round(float(t["p50_ms"]) / 1000, 2),
                     "p95_seconds": round(float(t["p95_ms"]) / 1000, 2), "avg_cost_usd": round(float(t["avg_cost"]), 5),
                     "max_cost_usd": round(float(t["max_cost"]), 5), "total_cost_usd": round(float(t["total_cost"]), 4),
                     "input_tokens": int(t["tin"]), "output_tokens": int(t["tout"])},
        "review": {"reviewed": n_reviewed, "approved_without_edits": reviewed["approved_clean"], "approved_after_edits": reviewed["approved_edited"],
                   "rejected": reviewed["rejected"],
                   "approval_without_edits_rate": round(reviewed["approved_clean"] / n_reviewed, 3) if n_reviewed else None},
        "checker": {"clean": flagged["clean"], "blocked": flagged["blocked"]},
    }
