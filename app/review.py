"""Human review: approve, edit or reject a draft, plus the measured statistics behind the success targets."""
from __future__ import annotations

from .agents import checker
from .db import DB, Tx, j
from .web import normalize


class ReviewError(Exception):
    pass


RETRYABLE = ("failed", "dry_run")


def _locked_draft(t: Tx, draft_id: int) -> dict:
    """The draft with its lead and facts, locked so that approve, edit, reject and send cannot overlap."""
    row = t.one("SELECT d.*, row_to_json(l.*) AS lead, b.facts, i.offer FROM drafts d JOIN leads l ON l.id = d.lead_id "
                "LEFT JOIN briefs b ON b.lead_id = d.lead_id LEFT JOIN icps i ON i.id = l.icp_id WHERE d.id = %s FOR UPDATE OF d", (draft_id,))
    if row is None:
        raise ReviewError("draft not found")
    return row


def _require(row: dict, action: str, *statuses: str) -> None:
    if row["status"] not in statuses:
        raise ReviewError(f"only {' or '.join(statuses)} drafts can be {action} (this one is {row['status']})")


def _save_edit(t: Tx, row: dict, subject: str, body: str) -> dict:
    subject, body = subject.strip(), body.strip()
    if not subject or not body:
        raise ReviewError("subject and body cannot be empty")
    if subject == row["subject"] and body == row["body"]:
        return row
    result = checker.check(subject, body, row["claims"], row["facts"] or [], row["lead"], row["offer"] or "")
    # a verdict on a claim that is still in the email, word for word, outlives an edit elsewhere
    body_n = normalize(body)
    kept = [f for f in row["checks"].get("flags", []) if f["code"] == "unsupported_claim" and normalize(f.get("sentence", "")) in body_n]
    result = checker.with_flags(result, kept)
    t.run("UPDATE drafts SET subject = %s, body = %s, checks = %s, edited = TRUE, original_subject = COALESCE(original_subject, %s), "
          "original_body = COALESCE(original_body, %s) WHERE id = %s", (subject, body, j(result), row["subject"], row["body"], row["id"]))
    t.event("edited", lead_id=row["lead_id"], draft_id=row["id"], passed=result["passed"])
    return {**row, "subject": subject, "body": body, "checks": result, "edited": True}


def _blockers(checks: dict) -> set[str]:
    return {f["message"] for f in checks.get("flags", []) if f["severity"] == "block"}


def approve(db: DB, draft_id: int, override: bool = False, subject: str | None = None, body: str | None = None,
            mailer: str | None = None) -> dict:
    """Approve the draft, saving the reviewer's text (if given) in the same transaction, so that what was on screen is what is sent.
    An override covers only the blocking flags the reviewer has already seen, not new ones raised by this edit.
    `mailer` is what the approval is for: with another mailer the draft needs a new approval."""
    refused = ""
    with db.tx() as t:
        before = _locked_draft(t, draft_id)
        _require(before, "approved", "pending")
        row = _save_edit(t, before, before["subject"] if subject is None else subject, before["body"] if body is None else body)
        now, new = _blockers(row["checks"]), _blockers(row["checks"]) - _blockers(before["checks"])
        if new:
            refused = "your edit was saved but not approved, because the checker blocked it: " + "; ".join(sorted(new))
        elif now and not override:
            refused = "the checker blocked this draft; fix it, or approve with an explicit override"
        else:
            t.run("UPDATE drafts SET status = 'approved', approved_at = now(), approved_for = %s WHERE id = %s", (mailer, draft_id))
            t.event("approved", lead_id=row["lead_id"], draft_id=draft_id, edited=row["edited"], override=bool(override and now))
    if refused:  # raised outside the transaction, so that the edit is kept
        raise ReviewError(refused)
    return {"id": draft_id, "status": "approved"}


def reject(db: DB, draft_id: int, reason: str = "") -> dict:
    """Reject a pending draft, or cancel an approved one that has not been sent yet."""
    with db.tx() as t:
        row = _locked_draft(t, draft_id)
        _require(row, "rejected", "pending", "approved")
        t.run("UPDATE drafts SET status = 'rejected', reject_reason = %s, approved_at = NULL, approved_for = NULL WHERE id = %s", (reason[:300], draft_id))
        t.event("rejected", lead_id=row["lead_id"], draft_id=draft_id, reason=reason[:300], was=row["status"])
    return {"id": draft_id, "status": "rejected"}


def edit(db: DB, draft_id: int, subject: str, body: str) -> dict:
    with db.tx() as t:
        row = _locked_draft(t, draft_id)
        _require(row, "edited", "pending")
        row = _save_edit(t, row, subject, body)
    return {"id": draft_id, "checks": row["checks"], "edited": row["edited"]}


def retry(db: DB, draft_id: int) -> dict:
    """Put a failed or dry-run draft back in the queue. It needs a fresh approval, because a failed send may have been delivered."""
    with db.tx() as t:
        row = _locked_draft(t, draft_id)
        _require(row, "retried", *RETRYABLE)
        t.run("UPDATE drafts SET status = 'pending', approved_at = NULL, approved_for = NULL, sent_at = NULL, provider = NULL, provider_message_id = NULL, "
              "error = NULL WHERE id = %s", (draft_id,))
        t.event("draft_retried", lead_id=row["lead_id"], draft_id=draft_id, was=row["status"], error=row["error"])
    return {"id": draft_id, "status": "pending"}


def stats(db: DB, workspace: str = "") -> dict:
    ws, own_drafts = (workspace,), "FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE l.workspace = %s"
    leads = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM leads WHERE workspace = %s GROUP BY status", ws)}
    drafts = {r["status"]: r["n"] for r in db.all(f"SELECT d.status, COUNT(*) AS n {own_drafts} GROUP BY d.status", ws)}
    t = db.one("SELECT COUNT(*) AS n, COALESCE(AVG(total_ms), 0) AS avg_ms, COALESCE(percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms), 0) AS p50_ms, "
               "COALESCE(percentile_cont(0.95) WITHIN GROUP (ORDER BY total_ms), 0) AS p95_ms, COALESCE(AVG(cost_usd), 0) AS avg_cost, "
               "COALESCE(MAX(cost_usd), 0) AS max_cost, COALESCE(SUM(cost_usd), 0) AS total_cost, COALESCE(SUM(input_tokens), 0) AS tin, "
               "COALESCE(SUM(output_tokens), 0) AS tout FROM leads WHERE workspace = %s AND total_ms IS NOT NULL AND status IN ('drafted', 'skipped')", ws)
    reviewed = db.one("SELECT COUNT(*) FILTER (WHERE approved_at IS NOT NULL AND NOT edited) AS approved_clean, "
                      "COUNT(*) FILTER (WHERE approved_at IS NOT NULL AND edited) AS approved_edited, "
                      f"COUNT(*) FILTER (WHERE d.status = 'rejected') AS rejected {own_drafts}", ws)
    n_reviewed = reviewed["approved_clean"] + reviewed["approved_edited"] + reviewed["rejected"]
    flagged = db.one("SELECT COUNT(*) FILTER (WHERE (checks->>'passed')::boolean) AS clean, COUNT(*) FILTER (WHERE NOT (checks->>'passed')::boolean) AS blocked " + own_drafts, ws)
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
