"""Settings from the environment. Safe by default: sample leads, dry-run mailer, nothing leaves the building.

Real sending needs ALL of: SCOUTLINE_SENDING_ENABLED=1, SENDGRID_API_KEY, SCOUTLINE_FROM_EMAIL, SCOUTLINE_FROM_NAME,
SCOUTLINE_POSTAL_ADDRESS (CAN-SPAM), SCOUTLINE_PUBLIC_URL (for the opt-out link) and SCOUTLINE_API_TOKEN.
Demo mode (SCOUTLINE_DEMO_MODE=1) hard-forces the sandbox: fictional sample leads, a rule-based model, dry-run mailer.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DEFAULT_SECRET = "scoutline-demo-secret-change-me"


def _b(name: str, default: bool = False) -> bool:
    return os.environ.get(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _public_https(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and "." in host and not host.replace(".", "").isdigit() and not host.endswith((".local", ".localhost", ".internal", ".lan"))


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.environ.get("DATABASE_URL", ""))
    redis_url: str = field(default_factory=lambda: os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    demo_mode: bool = field(default_factory=lambda: _b("SCOUTLINE_DEMO_MODE", False))
    keep_data: bool = field(default_factory=lambda: _b("SCOUTLINE_KEEP_DATA", False))  # this database holds real leads: never wipe it
    retention_days: int = field(default_factory=lambda: _i("SCOUTLINE_RETENTION_DAYS", 0))  # delete older leads; 0 keeps them
    api_token: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_API_TOKEN", ""))
    secret: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_SECRET", DEFAULT_SECRET))
    public_url: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_PUBLIC_URL", "http://localhost:8000").rstrip("/"))
    # models
    anthropic_key: str = field(default_factory=lambda: os.environ.get("ANTHROPIC_API_KEY", ""))
    research_model: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_RESEARCH_MODEL", "claude-sonnet-5-5"))
    draft_model: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_DRAFT_MODEL", "claude-sonnet-5-5"))
    fast_model: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_FAST_MODEL", "claude-haiku-5-5"))
    llm_mode: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_LLM_MODE", "auto"))  # auto|live|replay
    cassette: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_CASSETTE", ""))
    max_cost_per_lead_usd: float = field(default_factory=lambda: _f("SCOUTLINE_MAX_COST_PER_LEAD_USD", 0.10))
    # sources
    apollo_key: str = field(default_factory=lambda: os.environ.get("APOLLO_API_KEY", ""))
    # sending
    sending_enabled: bool = field(default_factory=lambda: _b("SCOUTLINE_SENDING_ENABLED", False))
    sendgrid_key: str = field(default_factory=lambda: os.environ.get("SENDGRID_API_KEY", ""))
    from_email: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_FROM_EMAIL", ""))
    from_name: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_FROM_NAME", ""))
    postal_address: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_POSTAL_ADDRESS", ""))
    daily_send_cap: int = field(default_factory=lambda: _i("SCOUTLINE_DAILY_SEND_CAP", 25))
    min_send_interval_s: int = field(default_factory=lambda: _i("SCOUTLINE_MIN_SEND_INTERVAL_S", 30))
    per_domain_cooldown_days: int = field(default_factory=lambda: _i("SCOUTLINE_PER_DOMAIN_COOLDOWN_DAYS", 30))
    # web fetching
    user_agent: str = field(default_factory=lambda: os.environ.get("SCOUTLINE_USER_AGENT", "ScoutlineBot/0.1 (+https://github.com/devhamza246/scoutline)"))
    fetch_timeout_s: float = field(default_factory=lambda: _f("SCOUTLINE_FETCH_TIMEOUT_S", 8.0))
    max_leads_per_icp: int = field(default_factory=lambda: _i("SCOUTLINE_MAX_LEADS_PER_ICP", 10))
    sendgrid_sandbox: bool = field(default_factory=lambda: _b("SCOUTLINE_SENDGRID_SANDBOX", False))
    max_csv_leads: int = field(default_factory=lambda: _i("SCOUTLINE_MAX_CSV_LEADS", 50))

    @property
    def use_sandbox(self) -> bool:
        """Sample leads + rule-based model + dry-run mailer."""
        return self.demo_mode

    @property
    def can_send_for_real(self) -> bool:
        return not self.sending_blockers()

    def sending_blockers(self) -> list[str]:
        out = []
        if self.demo_mode:
            out.append("demo mode is on (sandbox)")
        if not self.sending_enabled:
            out.append("SCOUTLINE_SENDING_ENABLED is not set")
        if len(self.secret) < 32 or "change-me" in self.secret.lower():
            out.append("SCOUTLINE_SECRET is a placeholder or shorter than 32 characters (opt-out links would be forgeable)")
        if not _public_https(self.public_url):
            out.append("SCOUTLINE_PUBLIC_URL is not a public https address (recipients could not open the opt-out link)")
        for name, val in (("SENDGRID_API_KEY", self.sendgrid_key), ("SCOUTLINE_FROM_EMAIL", self.from_email),
                          ("SCOUTLINE_FROM_NAME", self.from_name), ("SCOUTLINE_POSTAL_ADDRESS", self.postal_address),
                          ("SCOUTLINE_API_TOKEN", self.api_token)):
            if not val:
                out.append(f"{name} is not set")
        return out
