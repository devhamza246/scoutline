"""Mailers. `DryRunMailer` records instead of sending (the default); `SendGridMailer` sends through SendGrid's v3 API."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from .config import Settings


@dataclass
class Message:
    to_email: str
    to_name: str
    subject: str
    text: str
    from_email: str
    from_name: str
    headers: dict[str, str] = field(default_factory=dict)


class MailerError(Exception):
    pass


class MailerBusy(MailerError):
    """The provider certainly did not accept the message and asked us to come back later: safe to send again."""


class Mailer(Protocol):
    name: str

    def send(self, msg: Message) -> str: ...


class DryRunMailer:
    name = "dry-run"

    def __init__(self) -> None:
        self.outbox: list[Message] = []

    def send(self, msg: Message) -> str:
        self.outbox.append(msg)
        return f"dryrun-{uuid.uuid4().hex[:12]}"


class SendGridMailer:
    name = "sendgrid"
    URL = "https://api.sendgrid.com/v3/mail/send"

    def __init__(self, settings: Settings, sandbox: bool = False, client: httpx.Client | None = None):
        self.key, self.sandbox, self.client = settings.sendgrid_key, sandbox, client
        if sandbox:  # SendGrid checks the message but delivers nothing
            self.name = "sendgrid-sandbox"

    def send(self, msg: Message) -> str:
        payload = {
            "personalizations": [{"to": [{"email": msg.to_email, **({"name": msg.to_name} if msg.to_name.strip() else {})}]}],
            "from": {"email": msg.from_email, "name": msg.from_name},
            "subject": msg.subject,
            "content": [{"type": "text/plain", "value": msg.text}],
            "headers": msg.headers,
            "tracking_settings": {"click_tracking": {"enable": False, "enable_text": False}, "open_tracking": {"enable": False}},
            "mail_settings": {"sandbox_mode": {"enable": self.sandbox}},
        }
        client = self.client or httpx.Client(timeout=30)
        try:
            resp = client.post(self.URL, json=payload, headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
        except httpx.ConnectError as exc:
            raise MailerBusy("SendGrid could not be reached") from exc
        if resp.status_code in (200, 202):
            return resp.headers.get("X-Message-Id", "sendgrid-accepted")
        if resp.status_code == 401:
            raise MailerError("SendGrid rejected the API key (401)")
        if resp.status_code == 429:
            raise MailerBusy("SendGrid rate limit reached (429)")
        raise MailerError(f"SendGrid returned {resp.status_code}: {resp.text[:200]}")


def delivers(mailer: Mailer) -> bool:
    """True if a send reaches the recipient."""
    return mailer.name not in ("dry-run", "sendgrid-sandbox")


def make_mailer(settings: Settings, sandbox: bool = False) -> Mailer:
    if settings.can_send_for_real:
        return SendGridMailer(settings, sandbox=sandbox or settings.sendgrid_sandbox)
    return DryRunMailer()
