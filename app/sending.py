"""Sending and compliance. Nothing leaves without an approved draft, and every send re-checks the rules at send time.

Enforced here (not in the UI): approval required, business-email-only, suppression list (email and domain), opt-out link and
postal address in every email (CAN-SPAM), List-Unsubscribe headers, daily cap, minimum interval between real sends, a per-company
cooldown, and no delivery to reserved/test domains. Sandbox mode uses the dry-run mailer, which records and delivers nothing.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import datetime, timezone

from .config import Settings
from .db import DB
from .mailer import Mailer, MailerError, Message
from .sources import business_email_problem

UNDELIVERABLE_TLDS = (".example", ".test", ".invalid", ".localhost", ".local", ".internal", ".lan")


# --- opt-out tokens ----------------------------------------------------------------------------------------------
def make_token(settings: Settings, email: str) -> str:
    raw = base64.urlsafe_b64encode(email.lower().encode()).decode().rstrip("=")
    sig = hmac.new(settings.secret.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{raw}.{sig}"


def verify_token(settings: Settings, token: str) -> str | None:
    try:
        raw, sig = token.split(".", 1)
        expected = hmac.new(settings.secret.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected):
            return None
        return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
    except (ValueError, UnicodeDecodeError):
        return None


def unsubscribe_url(settings: Settings, email: str) -> str:
    return f"{settings.public_url}/u/{make_token(settings, email)}"


def suppress(db: DB, email: str, reason: str) -> bool:
    row = db.insert("INSERT INTO suppressions (email, reason) VALUES (lower(%s), %s) ON CONFLICT DO NOTHING RETURNING id", (email, reason))
    if row:
        db.event("suppressed", email=email, reason=reason)
    return row is not None


# --- composing ---------------------------------------------------------------------------------------------------
def footer(settings: Settings, email: str) -> str:
    return ("\n\n--\nYou are receiving this one-off business email because your work address appears in professional contact data. "
            f"To never hear from us again, opt out here: {unsubscribe_url(settings, email)}\n"
            f"{settings.from_name or 'Scoutline'}, {settings.postal_address or '(postal address not configured)'}")


def compose(settings: Settings, lead: dict, draft: dict) -> Message:
    url = unsubscribe_url(settings, lead["email"])
    return Message(
        to_email=lead["email"], to_name=f"{lead['first_name']} {lead['last_name']}".strip(), subject=draft["subject"],
        text=draft["body"].rstrip() + footer(settings, lead["email"]),
        from_email=settings.from_email or "noreply@scoutline.example", from_name=settings.from_name or "Scoutline",
        headers={"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"})


# --- rules -------------------------------------------------------------------------------------------------------
def _today_start() -> datetime:
    return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def send_allowed(db: DB, settings: Settings, lead: dict, draft: dict, real: bool) -> tuple[bool, str, bool]:
    """(allowed, reason, retry_later). `retry_later` means a rate limit, so the draft stays approved and is picked up again."""
    if draft["status"] not in ("approved", "sending"):
        return False, "the draft is not approved", False
    problem = business_email_problem(lead["email"])
    if problem:
        return False, problem, False
    if lead["email_domain"].lower().endswith(UNDELIVERABLE_TLDS) and real:
        return False, "the address is on a reserved/test domain and cannot be delivered", False
    sup = db.one("SELECT reason FROM suppressions WHERE lower(email) = lower(%s) OR lower(domain) = %s LIMIT 1",
                 (lead["email"], lead["email_domain"].lower()))
    if sup:
        return False, f"suppressed ({sup['reason']})", False
    sent_today = db.one("SELECT COUNT(*) AS n FROM events WHERE kind IN ('sent', 'dry_run_sent') AND at >= %s", (_today_start(),))["n"]
    if sent_today >= settings.daily_send_cap:
        return False, f"daily send cap of {settings.daily_send_cap} reached", True
    if real and settings.min_send_interval_s:
        last = db.one("SELECT at FROM events WHERE kind = 'sent' ORDER BY at DESC LIMIT 1")
        if last and (datetime.now(timezone.utc) - last["at"]).total_seconds() < settings.min_send_interval_s:
            return False, f"minimum interval of {settings.min_send_interval_s}s between sends", True
    cooled = db.one("SELECT 1 FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE lower(l.company_domain) = lower(%s) AND d.status = 'sent' "
                    "AND d.id <> %s AND d.sent_at > now() - make_interval(days => %s) LIMIT 1",
                    (lead["company_domain"], draft["id"], settings.per_domain_cooldown_days))
    if cooled and real:
        return False, f"another email went to this company in the last {settings.per_domain_cooldown_days} days", False
    return True, "ok", False


def send_draft(db: DB, settings: Settings, draft_id: int, mailer: Mailer) -> tuple[str, str]:
    """Send one approved draft. Returns (status, detail). Safe to call twice: only one caller can claim the draft."""
    row = db.one("SELECT d.*, row_to_json(l.*) AS lead FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE d.id = %s", (draft_id,))
    if row is None:
        return "missing", "no such draft"
    lead = row.pop("lead")
    real = mailer.name != "dry-run"
    ok, reason, retry = send_allowed(db, settings, lead, row, real)
    if not ok:
        if retry:
            return "approved", reason
        db.run("UPDATE drafts SET status = 'suppressed', error = %s WHERE id = %s AND status = 'approved'", (reason, draft_id))
        db.event("send_blocked", lead_id=lead["id"], draft_id=draft_id, reason=reason)
        return "suppressed", reason
    claimed = db.run("UPDATE drafts SET status = 'sending' WHERE id = %s AND status = 'approved'", (draft_id,))
    if not claimed:
        return "skipped", "already being sent or not approved"
    try:
        message_id = mailer.send(compose(settings, lead, row))
    except (MailerError, Exception) as exc:  # noqa: BLE001  (any provider failure must leave a trace and not crash the batch)
        db.run("UPDATE drafts SET status = 'failed', error = %s WHERE id = %s", (str(exc)[:300], draft_id))
        db.event("send_failed", lead_id=lead["id"], draft_id=draft_id, error=str(exc)[:300], provider=mailer.name)
        return "failed", str(exc)[:300]
    db.run("UPDATE drafts SET status = 'sent', sent_at = now(), provider = %s, provider_message_id = %s, error = NULL WHERE id = %s",
           (mailer.name, message_id, draft_id))
    db.event("dry_run_sent" if not real else "sent", lead_id=lead["id"], draft_id=draft_id, provider=mailer.name,
             message_id=message_id, to=lead["email"])
    return "sent", message_id


def drain(db: DB, settings: Settings, mailer: Mailer, limit: int = 50) -> dict:
    """Send approved drafts, oldest first, until a rate limit says wait."""
    out = {"sent": 0, "blocked": 0, "failed": 0, "waiting": 0}
    for r in db.all("SELECT id FROM drafts WHERE status = 'approved' ORDER BY approved_at, id LIMIT %s", (limit,)):
        status, _detail = send_draft(db, settings, r["id"], mailer)
        if status == "sent":
            out["sent"] += 1
        elif status == "approved":
            out["waiting"] += 1
            break
        elif status == "suppressed":
            out["blocked"] += 1
        elif status == "failed":
            out["failed"] += 1
    return out
