"""Personal data: forget one person on request, and delete old leads when a retention period is set.

Log entries stay, because the daily cap and the statistics count them, but without anything that names the person. The opt-out list
is never shortened: forgetting someone adds them to it, so that a later import cannot write to them again.
"""
from __future__ import annotations

from .config import Settings
from .db import DB, Tx
from .sending import SEND_LOCK

_SCRUB = "UPDATE events SET detail = detail - '{email,to,error}'::text[] WHERE "


def _delete(t: Tx, lead_ids: list[int]) -> int:
    t.run(_SCRUB + "lead_id = ANY(%s)", (lead_ids,))
    return t.run("DELETE FROM leads WHERE id = ANY(%s)", (lead_ids,))  # briefs and drafts go with their lead


def forget_person(db: DB, email: str, workspace: str = "") -> dict:
    """Delete the person's lead, brief and drafts, take the address out of the log, and never write to them again."""
    with db.tx() as t:
        t.one("SELECT pg_advisory_xact_lock(%s)", (SEND_LOCK,))  # no send may start meanwhile
        leads = t.all("SELECT l.id, EXISTS (SELECT 1 FROM drafts d WHERE d.lead_id = l.id AND d.status = 'sending') AS sending FROM leads l "
                      "WHERE l.workspace = %s AND lower(l.email) = lower(%s)", (workspace, email))
        if any(lead["sending"] for lead in leads):
            raise ValueError("an email to this person is being sent right now; try again in a minute")
        t.insert("INSERT INTO suppressions (email, reason, workspace) VALUES (lower(%s), 'asked to be forgotten', %s) ON CONFLICT DO NOTHING RETURNING id",
                 (email, workspace))
        t.run(_SCRUB + "workspace = %s AND (lower(detail->>'email') = lower(%s) OR lower(detail->>'to') = lower(%s))", (workspace, email, email))
        deleted = _delete(t, [lead["id"] for lead in leads])
        t.event("person_forgotten", workspace=workspace, leads=deleted)
    return {"leads": deleted}


def purge_old_leads(db: DB, settings: Settings) -> int:
    """Delete leads older than SCOUTLINE_RETENTION_DAYS (0 = keep forever). A lead stays while the company cooldown still needs it."""
    days = settings.retention_days
    if days <= 0:
        return 0
    with db.tx() as t:
        t.one("SELECT pg_advisory_xact_lock(%s)", (SEND_LOCK,))
        old = t.all("SELECT l.id FROM leads l WHERE l.created_at < now() - make_interval(days => %s) AND l.status <> 'researching' "
                    "AND NOT EXISTS (SELECT 1 FROM drafts d WHERE d.lead_id = l.id AND (d.status = 'sending' OR d.sent_at > now() - make_interval(days => %s)))",
                    (days, settings.per_domain_cooldown_days))
        deleted = _delete(t, [r["id"] for r in old])
        t.run(_SCRUB + "at < now() - make_interval(days => %s) AND detail ?| '{email,to,error}'::text[]", (days,))
        if deleted:
            t.event("old_leads_deleted", leads=deleted, older_than_days=days)
    return deleted
