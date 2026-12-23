"""Sending and compliance. Nothing leaves without an approved draft, and every send re-checks the rules at send time.

Enforced here (not in the UI): approval required, business-email-only, suppression list (email and domain), opt-out link and
postal address in every email (CAN-SPAM), List-Unsubscribe headers, daily cap, minimum interval between real sends, a per-company
cooldown, and no delivery to reserved/test domains. Sandbox mode uses the dry-run mailer, which records and delivers nothing.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from datetime import datetime, timezone

from .config import Settings
from .db import DB, Tx
from .mailer import Mailer, MailerBusy, Message, delivers
from .sources import business_email_problem

log = logging.getLogger(__name__)
SEND_LOCK = 7265001  # advisory lock: one claim at a time across all workers
UNDELIVERABLE_TLDS = (".example", ".test", ".invalid", ".localhost", ".local", ".internal", ".lan")


# --- opt-out tokens ----------------------------------------------------------------------------------------------
def make_token(settings: Settings, email: str, workspace: str = "") -> str:
    text = email.lower() + (f"\n{workspace}" if workspace else "")
    raw = base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")
    sig = hmac.new(settings.secret.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{raw}.{sig}"


def read_token(settings: Settings, token: str) -> tuple[str, str] | None:
    """(email, workspace) if the signature is right."""
    try:
        raw, sig = token.split(".", 1)
        expected = hmac.new(settings.secret.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig.encode(), expected.encode()):
            return None
        email, _, workspace = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode().partition("\n")
        return email, workspace
    except (ValueError, UnicodeDecodeError):
        return None


def verify_token(settings: Settings, token: str) -> str | None:
    found = read_token(settings, token)
    return found[0] if found else None


def unsubscribe_url(settings: Settings, email: str, workspace: str = "") -> str:
    return f"{settings.public_url}/u/{make_token(settings, email, workspace)}"


def is_suppressed(db: DB | Tx, email: str, workspace: str = "") -> str | None:
    """The reason if this address, its domain or a parent of its domain is on the suppression list."""
    domain = email.rsplit("@", 1)[-1].lower()
    parts = domain.split(".")
    domains = [".".join(parts[i:]) for i in range(max(len(parts) - 1, 1))]
    row = db.one("SELECT reason FROM suppressions WHERE workspace = %s AND (lower(email) = lower(%s) OR lower(domain) = ANY(%s)) LIMIT 1",
                 (workspace, email, domains))
    return row["reason"] if row else None


def suppress(db: DB, reason: str, email: str | None = None, domain: str | None = None, workspace: str = "") -> bool:
    """Add an address or a whole domain, and cancel its drafts that are still waiting."""
    with db.tx() as t:
        row = t.insert("INSERT INTO suppressions (email, domain, reason, workspace) VALUES (lower(%s), lower(%s), %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                       (email, domain, reason, workspace))
        t.run("UPDATE drafts SET status = 'suppressed', error = %s WHERE status IN ('pending', 'approved') AND lead_id IN "
              "(SELECT id FROM leads WHERE workspace = %s AND (lower(email) = lower(%s) OR email_domain = lower(%s) OR email_domain LIKE '%%.' || lower(%s)))",
              (reason, workspace, email, domain, domain))
        if row:
            t.event("suppressed", workspace=workspace, email=email, domain=domain, reason=reason)
    return row is not None


# --- composing ---------------------------------------------------------------------------------------------------
def footer(settings: Settings, email: str, workspace: str = "") -> str:
    return ("\n\n--\nYou are receiving this one-off business email because your work address appears in professional contact data. "
            f"To never hear from us again, opt out here: {unsubscribe_url(settings, email, workspace)}\n"
            f"{settings.from_name or 'Scoutline'}, {settings.postal_address or '(postal address not configured)'}")


def compose(settings: Settings, lead: dict, draft: dict) -> Message:
    url = unsubscribe_url(settings, lead["email"], lead.get("workspace", ""))
    return Message(
        to_email=lead["email"], to_name=f"{lead['first_name']} {lead['last_name']}".strip(), subject=draft["subject"],
        text=draft["body"].rstrip() + footer(settings, lead["email"], lead.get("workspace", "")),
        from_email=settings.from_email or "noreply@scoutline.example", from_name=settings.from_name or "Scoutline",
        headers={"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"})


# --- rules -------------------------------------------------------------------------------------------------------
def _today_start() -> datetime:
    return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def send_allowed(db: DB | Tx, settings: Settings, lead: dict, draft: dict, real: bool) -> tuple[bool, str, bool]:
    """(allowed, reason, retry_later). `retry_later` means a rate limit, so the draft stays approved and is picked up again."""
    if draft["status"] != "approved":
        return False, "the draft is not approved", False
    problem = business_email_problem(lead["email"])
    if problem:
        return False, problem, False
    if lead["email_domain"].lower().endswith(UNDELIVERABLE_TLDS) and real:
        return False, "the address is on a reserved/test domain and cannot be delivered", False
    sup = is_suppressed(db, lead["email"], lead["workspace"])
    if sup:
        return False, f"suppressed ({sup})", False
    sent_today = db.one("SELECT COUNT(*) AS n FROM events WHERE workspace = %s AND kind = %s AND at >= %s",
                        (lead["workspace"], "sent" if real else "dry_run_sent", _today_start()))["n"]
    in_flight = db.one("SELECT COUNT(*) AS n FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE d.status = 'sending' AND l.workspace = %s", (lead["workspace"],))["n"]
    if sent_today + in_flight >= settings.daily_send_cap:
        return False, f"daily send cap of {settings.daily_send_cap} reached", True
    if real and settings.min_send_interval_s:
        last = db.one("SELECT at FROM events WHERE kind IN ('sent', 'send_started') ORDER BY at DESC LIMIT 1")
        if last and (datetime.now(timezone.utc) - last["at"]).total_seconds() < settings.min_send_interval_s:
            return False, f"minimum interval of {settings.min_send_interval_s}s between sends", True
    if real:
        other = db.one("SELECT d.status FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE lower(l.company_domain) = lower(%s) AND d.id <> %s "
                       "AND (d.status = 'sending' OR (d.status = 'sent' AND d.provider IS DISTINCT FROM 'dry-run' "
                       "AND d.sent_at > now() - make_interval(days => %s))) ORDER BY d.status DESC LIMIT 1",
                       (lead["company_domain"], draft["id"], settings.per_domain_cooldown_days))
        if other and other["status"] == "sending":
            return False, "another email to this company is being sent", True
        if other:
            return False, f"another email went to this company in the last {settings.per_domain_cooldown_days} days", False
    return True, "ok", False


def _claim(db: DB, settings: Settings, draft_id: int, mailer: Mailer) -> tuple[dict | None, tuple[str, str]]:
    """Check the rules and mark the draft as being sent, one caller at a time, so that parallel workers cannot pass a limit together."""
    real = delivers(mailer)
    with db.tx() as t:
        t.one("SELECT pg_advisory_xact_lock(%s)", (SEND_LOCK,))
        row = t.one("SELECT d.*, row_to_json(l.*) AS lead FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE d.id = %s FOR UPDATE OF d", (draft_id,))
        if row is None:
            return None, ("missing", "no such draft")
        if row["status"] in ("sending", "sent", "dry_run"):
            return None, ("skipped", "already sent or being sent")
        if row["status"] == "approved" and row["approved_for"] not in (None, mailer.name):
            reason = f"approved for {row['approved_for']}, but the mailer is now {mailer.name}: approve it again"
            t.run("UPDATE drafts SET status = 'pending', approved_at = NULL, approved_for = NULL WHERE id = %s", (draft_id,))
            t.event("approval_expired", lead_id=row["lead_id"], draft_id=draft_id, reason=reason)
            return None, ("pending", reason)
        ok, reason, retry = send_allowed(t, settings, row["lead"], row, real)
        if not ok:
            if retry:
                return None, ("approved", reason)
            t.run("UPDATE drafts SET status = 'suppressed', error = %s WHERE id = %s AND status = 'approved'", (reason, draft_id))
            t.event("send_blocked", lead_id=row["lead_id"], draft_id=draft_id, reason=reason)
            return None, ("suppressed", reason)
        t.run("UPDATE drafts SET status = 'sending' WHERE id = %s", (draft_id,))
        if real:
            t.event("send_started", lead_id=row["lead_id"], draft_id=draft_id)
        return row, ("", "")


def send_draft(db: DB, settings: Settings, draft_id: int, mailer: Mailer) -> tuple[str, str]:
    """Send one approved draft. Returns (status, detail). Safe to call twice: only one caller can claim the draft."""
    real = delivers(mailer)
    row, outcome = _claim(db, settings, draft_id, mailer)
    if row is None:
        return outcome
    lead = row["lead"]
    try:
        message_id = mailer.send(compose(settings, lead, row))
    except MailerBusy as exc:  # certainly not delivered: keep the approval and try again later
        with db.tx() as t:
            t.run("UPDATE drafts SET status = 'approved', error = %s WHERE id = %s", (str(exc)[:300], draft_id))
            t.event("send_postponed", lead_id=lead["id"], draft_id=draft_id, reason=str(exc)[:300])
        return "approved", str(exc)[:300]
    except Exception as exc:  # any provider failure must leave a trace and not crash the batch
        log.exception("sending draft %s failed", draft_id)
        with db.tx() as t:
            t.run("UPDATE drafts SET status = 'failed', error = %s WHERE id = %s", (str(exc)[:300], draft_id))
            t.event("send_failed", lead_id=lead["id"], draft_id=draft_id, error=str(exc)[:300], provider=mailer.name)
        return "failed", str(exc)[:300]
    status = "sent" if real else "dry_run"
    with db.tx() as t:
        t.run("UPDATE drafts SET status = %s, sent_at = now(), provider = %s, provider_message_id = %s, error = NULL WHERE id = %s",
              (status, mailer.name, message_id, draft_id))
        t.event("sent" if real else "dry_run_sent", lead_id=lead["id"], draft_id=draft_id, provider=mailer.name, message_id=message_id, to=lead["email"])
    return status, message_id if real else "recorded as a dry run, nothing was delivered"


def drain(db: DB, settings: Settings, mailer: Mailer, limit: int = 50) -> dict:
    """Send approved drafts, oldest first. When a rate limit says wait, the rest of that workspace waits too."""
    out = {"sent": 0, "blocked": 0, "failed": 0, "waiting": 0}
    waiting: set[str] = set()
    for r in db.all("SELECT d.id, l.workspace FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE d.status = 'approved' ORDER BY d.approved_at, d.id LIMIT %s", (limit,)):
        if r["workspace"] in waiting:
            continue
        status, _detail = send_draft(db, settings, r["id"], mailer)
        if status in ("sent", "dry_run"):
            out["sent"] += 1
        elif status == "approved":
            out["waiting"] += 1
            waiting.add(r["workspace"])
        elif status == "suppressed":
            out["blocked"] += 1
        elif status == "failed":
            out["failed"] += 1
    return out
