"""Rules for a copy that holds real leads: its data is never wiped, people can be forgotten, and a dry run stays a dry run."""
import importlib

import pytest
from fastapi.testclient import TestClient

from app import review
from app.api import create_app
from app.config import Settings
from app.demo_llm import DemoLLM
from app.mailer import DryRunMailer, make_mailer
from app.pipeline import create_icp, recently_contacted, run_icp_sync
from app.privacy import forget_person, purge_old_leads
from app.sending import is_suppressed, send_draft, suppress
from app.sources import ICP, SampleSource
from app.web import SampleWeb

OFFER = "we help logistics teams cut manual dispatch work with an AI scheduling assistant"
TOKEN = {"X-API-Token": "s3cret"}


class FakeSendGrid:
    name = "sendgrid"

    def __init__(self):
        self.outbox = []

    def send(self, msg):
        self.outbox.append(msg)
        return "id-1"


def real(settings, **kw):
    return Settings(**{**settings.__dict__, "demo_mode": False, "api_token": "s3cret", **kw})


def seed(db, settings, wanted=1):
    run_icp_sync(db, settings, create_icp(db, ICP(offer=OFFER, wanted=wanted)), DemoLLM(), SampleWeb(), SampleSource())
    db.run("UPDATE leads SET email = replace(email, '.example', '.com'), email_domain = replace(email_domain, '.example', '.com')")
    db.run("UPDATE events SET detail = detail || jsonb_build_object('email', l.email) FROM leads l WHERE l.id = lead_id AND kind = 'lead_added'")
    return db.all("SELECT d.id, d.lead_id, l.email, l.company_domain FROM drafts d JOIN leads l ON l.id = d.lead_id ORDER BY d.id")


def n(db, table):
    return db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


def mentions(db, text):
    return db.one("SELECT COUNT(*) AS n FROM events WHERE detail::text ILIKE '%%' || %s || '%%'", (text,))["n"]


# --- SCOUTLINE_KEEP_DATA ----------------------------------------------------------------------------------------------
@pytest.fixture
def tasks(database_url, monkeypatch):
    import app.tasks as t

    def load(**env):
        monkeypatch.setenv("DATABASE_URL", database_url)
        for k, v in {"SCOUTLINE_DEMO_MODE": "1", **env}.items():
            monkeypatch.setenv(k, v)
        return importlib.reload(t)
    yield load
    monkeypatch.undo()
    importlib.reload(t)


def test_the_scheduled_reset_keeps_the_opt_out_list(db, tasks):
    suppress(db, "opted out", email="optout@corp.com")
    t = tasks(SCOUTLINE_KEEP_DATA="1")
    assert t.reset_demo().startswith("skipped") and n(db, "suppressions") == 1
    assert "reset-demo" not in t.celery_app.conf.beat_schedule


def test_the_public_sandbox_is_still_reset(db, tasks):
    suppress(db, "opted out", email="optout@corp.com")
    t = tasks(SCOUTLINE_KEEP_DATA="0")
    assert t.reset_demo() == "reset" and n(db, "suppressions") == 0
    assert "reset-demo" in t.celery_app.conf.beat_schedule


def test_the_reset_endpoint_refuses(db, settings):
    keep = Settings(**{**settings.__dict__, "keep_data": True})
    with TestClient(create_app(keep, lambda i: None, lambda i: None)) as c:
        assert c.post("/api/demo/reset").status_code == 403
        assert c.get("/api/status").json()["can_reset"] is False


# --- forgetting a person ------------------------------------------------------------------------------------------------
def test_forgetting_removes_the_person_everywhere_but_remembers_not_to_write_again(db, settings):
    gone, kept = seed(db, settings, wanted=2)
    out = forget_person(db, gone["email"].upper())
    assert out == {"leads": 1}
    assert [r["email"] for r in db.all("SELECT email FROM leads")] == [kept["email"]]
    assert n(db, "drafts") == 1 and n(db, "briefs") == 1
    assert mentions(db, gone["email"]) == 0 and mentions(db, kept["email"]) == 1
    assert is_suppressed(db, gone["email"])


def test_forgetting_also_covers_people_who_were_only_ever_rejected(db, settings):
    db.event("lead_rejected", reason="duplicate", email="never@stored.com")
    assert forget_person(db, "never@stored.com") == {"leads": 0}
    assert mentions(db, "never@stored.com") == 0 and is_suppressed(db, "never@stored.com")


def test_a_sent_email_still_counts_towards_the_daily_cap_after_forgetting(db, settings):
    d = seed(db, settings)[0]
    db.event("sent", lead_id=d["lead_id"], draft_id=d["id"], to=d["email"])
    forget_person(db, d["email"])
    assert db.one("SELECT COUNT(*) AS n FROM events WHERE kind = 'sent'")["n"] == 1 and mentions(db, d["email"]) == 0


def test_a_person_is_not_forgotten_while_their_email_is_being_sent(db, settings):
    d = seed(db, settings)[0]
    db.run("UPDATE drafts SET status = 'sending'")
    with pytest.raises(ValueError, match="being sent"):
        forget_person(db, d["email"])
    assert n(db, "leads") == 1 and not is_suppressed(db, d["email"])


def test_forget_endpoint_needs_the_token_and_stays_in_its_workspace(db, settings):
    d = seed(db, settings)[0]
    db.run("UPDATE leads SET workspace = 'other'")
    with TestClient(create_app(real(settings), lambda i: None, lambda i: None)) as c:
        assert c.post("/api/people/forget", json={"email": d["email"]}).status_code == 401
        assert c.post("/api/people/forget", json={"email": "nonsense"}, headers=TOKEN).status_code == 422
        assert c.post("/api/people/forget", json={"email": d["email"]}, headers=TOKEN).json() == {"leads": 0}
        assert n(db, "leads") == 1
        db.run("UPDATE leads SET workspace = ''")
        assert c.post("/api/people/forget", json={"email": d["email"]}, headers=TOKEN).json() == {"leads": 1}


# --- retention ------------------------------------------------------------------------------------------------------------
def test_retention_is_off_by_default(db, settings):
    seed(db, settings)
    db.run("UPDATE leads SET created_at = now() - interval '10 years'")
    assert purge_old_leads(db, settings) == 0 and n(db, "leads") == 1


def test_retention_deletes_old_leads_and_keeps_opt_outs(db, settings):
    old, new = seed(db, settings, wanted=2)
    suppress(db, "opted out", email=old["email"])
    db.run("UPDATE leads SET created_at = now() - interval '100 days' WHERE id = %s", (old["lead_id"],))
    db.run("UPDATE events SET at = now() - interval '100 days' WHERE lead_id = %s", (old["lead_id"],))
    db.event("lead_rejected", email="old@rejected.com", reason="duplicate")
    db.run("UPDATE events SET at = now() - interval '100 days' WHERE detail->>'email' = 'old@rejected.com'")
    assert purge_old_leads(db, real(settings, retention_days=90)) == 1
    assert [r["email"] for r in db.all("SELECT email FROM leads")] == [new["email"]]
    assert mentions(db, "old@rejected.com") == 0 and mentions(db, new["email"]) == 1
    assert is_suppressed(db, old["email"])


def test_retention_never_undoes_the_company_cooldown(db, settings):
    d = seed(db, settings)[0]
    s = real(settings, retention_days=1, per_domain_cooldown_days=30)
    db.run("UPDATE leads SET created_at = now() - interval '40 days'")
    db.run("UPDATE events SET at = now() - interval '40 days'")
    db.run("UPDATE drafts SET status = 'sent', provider = 'sendgrid', sent_at = now() - interval '5 days'")
    assert purge_old_leads(db, s) == 0 and recently_contacted(db, d["company_domain"], 30)
    db.run("UPDATE drafts SET sent_at = now() - interval '31 days'")
    assert purge_old_leads(db, s) == 1


def test_retention_runs_only_when_it_is_set(tasks):
    assert "purge-old-leads" not in tasks().celery_app.conf.beat_schedule
    assert "purge-old-leads" in tasks(SCOUTLINE_RETENTION_DAYS="90").celery_app.conf.beat_schedule


# --- a dry run stays a dry run ---------------------------------------------------------------------------------------------
def test_an_approval_given_in_a_dry_run_is_not_sent_for_real(db, settings):
    d = seed(db, settings)[0]
    capped = real(settings, daily_send_cap=0)
    review.approve(db, d["id"], mailer="dry-run")
    assert send_draft(db, capped, d["id"], DryRunMailer())[0] == "approved"  # held back by the cap
    mailer = FakeSendGrid()
    status, detail = send_draft(db, real(settings), d["id"], mailer)
    assert status == "pending" and "approve it again" in detail and mailer.outbox == []
    review.approve(db, d["id"], mailer="sendgrid")
    assert send_draft(db, real(settings), d["id"], mailer)[0] == "sent" and len(mailer.outbox) == 1


def test_approving_through_the_api_records_the_mailer(db, settings):
    d = seed(db, settings)[0]
    with TestClient(create_app(real(settings), lambda i: None, lambda i: None)) as c:
        c.post(f"/api/drafts/{d['id']}/approve", json={}, headers=TOKEN)
    assert db.one("SELECT approved_for FROM drafts")["approved_for"] == "dry-run"


def test_a_sendgrid_sandbox_send_does_not_use_up_the_lead(db, settings):
    d = seed(db, settings)[0]
    s = real(settings, sending_enabled=True, sendgrid_key="k", from_email="a@b.com", from_name="A", postal_address="1 Main St",
             secret="x" * 32, public_url="https://outreach.example.com", sendgrid_sandbox=True)
    mailer = make_mailer(s)
    assert mailer.name == "sendgrid-sandbox"
    mailer.send = lambda msg: "sandbox-ok"
    review.approve(db, d["id"], mailer=mailer.name)
    assert send_draft(db, s, d["id"], mailer)[0] == "dry_run"
    assert not recently_contacted(db, d["company_domain"], 30)


# --- UI -------------------------------------------------------------------------------------------------------------------------
def test_ui_can_forget_a_person_and_block_a_company(monkeypatch):
    from test_safety_fixes import fake_api, ui
    calls = []
    at = ui(monkeypatch, fake_api(calls, **{"/people/forget": {"leads": 1}, "/suppressions": {"ok": True}})).run()
    at.text_input(key="forget_email").set_value("jane@acme.com")
    at.button(key="forget_go").click().run()
    at.text_input(key="block_who").set_value("acme.com")
    at.button(key="block_go").click().run()
    posts = [(c[1], c[2]["json"]) for c in calls if c[0] == "POST"]
    assert posts == [("/people/forget", {"email": "jane@acme.com"}), ("/suppressions", {"domain": "acme.com", "reason": "added by hand"})]
