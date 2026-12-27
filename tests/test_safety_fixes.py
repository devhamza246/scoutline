"""Regression tests for the December 2026 audit: approval, sending limits, recovery and retries."""
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from app import review
from app.api import create_app
from app.config import Settings
from app.demo_llm import DemoLLM
from app.llm import AnthropicLLM, LLMError
from app.mailer import DryRunMailer, MailerBusy, MailerError, Message, SendGridMailer
from app.pipeline import create_icp, process_lead, recently_contacted, recover_stuck, run_icp_sync, source_leads
from app.sending import drain, make_token, send_draft
from app.sources import ICP, SampleSource
from app.web import SampleWeb

ROOT = Path(__file__).resolve().parents[1]
OFFER = "we help logistics teams cut manual dispatch work with an AI scheduling assistant"
TOKEN = {"X-API-Token": "s3cret"}


def seed(db, settings, wanted=1, **icp):
    run_icp_sync(db, settings, create_icp(db, ICP(offer=OFFER, wanted=wanted, **icp)), DemoLLM(), SampleWeb(), SampleSource())
    return db.all("SELECT * FROM drafts ORDER BY id")


def real(settings, **kw):
    return Settings(**{**settings.__dict__, "demo_mode": False, "api_token": "s3cret", **kw})


def deliverable(db):
    db.run("UPDATE leads SET email = replace(email, '.example', '.com'), email_domain = replace(email_domain, '.example', '.com')")


class FakeSendGrid:
    name = "sendgrid"

    def __init__(self, exc=None, delay=0.0):
        self.exc, self.delay, self.sent = exc, delay, []

    def send(self, msg):
        time.sleep(self.delay)
        if self.exc:
            raise self.exc
        self.sent.append(msg)
        return "sg-1"


# --- approve and edit ------------------------------------------------------------------------------------------------
def test_approve_saves_the_reviewers_text_in_the_same_step(db, settings):
    d = seed(db, settings)[0]
    review.approve(db, d["id"], subject="A better subject", body=d["body"] + "\nP.S. thanks!")
    row = db.one("SELECT * FROM drafts")
    assert row["status"] == "approved" and row["subject"] == "A better subject" and row["edited"] and row["original_body"] == d["body"]


def test_approve_with_a_new_blocking_edit_keeps_the_edit_but_does_not_approve(db, settings):
    d = seed(db, settings)[0]
    bad = d["body"].replace("Best,", "We grew revenue by 47 percent. Best,")
    with pytest.raises(review.ReviewError, match="47"):
        review.approve(db, d["id"], override=True, subject=d["subject"], body=bad)  # nobody has seen these flags yet
    row = db.one("SELECT * FROM drafts")
    assert row["status"] == "pending" and "47 percent" in row["body"] and not row["checks"]["passed"]
    assert review.approve(db, d["id"], override=True, subject=d["subject"], body=bad)["status"] == "approved"


def test_an_edit_waits_for_an_approval_in_progress_and_then_is_refused(db, settings):
    d = seed(db, settings)[0]
    errors = []

    def edit():
        try:
            review.edit(db, d["id"], "Changed", "Changed after approval, 47 percent")
        except review.ReviewError as exc:
            errors.append(str(exc))
    with db.tx() as t:
        t.one("SELECT id FROM drafts WHERE id = %s FOR UPDATE", (d["id"],))
        th = threading.Thread(target=edit)
        th.start()
        time.sleep(0.3)
        t.run("UPDATE drafts SET status = 'approved' WHERE id = %s", (d["id"],))
    th.join(10)
    assert errors and db.one("SELECT body FROM drafts")["body"] == d["body"]


def test_an_approved_draft_can_still_be_cancelled(db, settings):
    d = seed(db, settings)[0]
    review.approve(db, d["id"])
    assert review.reject(db, d["id"], "changed my mind")["status"] == "rejected"
    assert send_draft(db, settings, d["id"], DryRunMailer())[0] == "suppressed"


def test_state_change_and_log_entry_are_saved_together(db, settings, monkeypatch):
    d = seed(db, settings)[0]
    import app.db as dbm
    monkeypatch.setattr(dbm.Tx, "event", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log down")))
    with pytest.raises(RuntimeError):
        review.approve(db, d["id"])
    assert db.one("SELECT status FROM drafts")["status"] == "pending"


def ui(monkeypatch, handler):
    sys.path.insert(0, str(ROOT / "ui"))
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(httpx, "request", handler)
    return AppTest.from_file(str(ROOT / "ui" / "app.py"), default_timeout=60)


STATUS = {"demo_mode": False, "sources": "apollo", "model": "m", "mailer": "sendgrid", "real_sending": True, "sending_blockers": [], "csv_import": False,
          "max_csv_leads": 0, "limits": {"daily_send_cap": 5, "min_send_interval_s": 60, "per_company_cooldown_days": 30}}
STATS = {"per_lead": {"avg_seconds": 1, "avg_cost_usd": 0}, "review": {"approval_without_edits_rate": None, "reviewed": 0}, "leads": {}, "drafts": {}, "checker": {}}
DRAFT = {"id": 1, "lead_id": 1, "subject": "S", "body": "original", "claims": [], "checks": {"passed": True, "flags": []}, "status": "pending", "facts": [],
         "error": None, "lead": {"first_name": "A", "last_name": "B", "title": "VP", "email": "a@b.com", "company_name": "C", "company_size": 1, "industry": "x", "source": "csv"}}


def fake_api(calls, **over):
    def request(method, url, **kw):
        path = url.split("/api", 1)[1]
        calls.append((method, path, kw))
        data = {"/status": STATUS, "/activity": [], "/stats": STATS, "/leads": [], "/drafts": [DRAFT] if (kw.get("params") or {}).get("status") == "pending" else [], **over}.get(path, {})
        code, data = data if isinstance(data, tuple) else (200, data)
        return httpx.Response(code, json=data, request=httpx.Request(method, url))
    return request


def test_ui_sends_the_edited_text_with_the_approval(monkeypatch):
    calls = []
    at = ui(monkeypatch, fake_api(calls, **{"/drafts/1/approve": (422, {"detail": "too long"})})).run()
    at.text_area(key="b1").set_value("my corrected text")
    at.button(key="a1").click().run()
    posts = [c for c in calls if c[0] == "POST"]
    assert [p[1] for p in posts] == ["/drafts/1/approve"] and posts[0][2]["json"]["body"] == "my corrected text"
    assert any("too long" in e.value for e in at.error)


def test_ui_does_not_wait_again_for_a_stuck_lead_on_every_rerun(monkeypatch):
    calls = []
    icp = {"id": 1, "status": "done", "found": 1, "lead_counts": {"researching": 1}, "error": None}
    at = ui(monkeypatch, fake_api(calls, **{"/icps/1": icp}))
    at.session_state["icp_id"] = 1
    at.run()
    assert sum(c[1] == "/icps/1" for c in calls) == 1


# --- when real sending may start -----------------------------------------------------------------------------------------
GOOD = dict(sending_enabled=True, sendgrid_key="k", from_email="a@b.com", from_name="A", postal_address="1 Main St", api_token="t", demo_mode=False,
            secret="0123456789abcdef0123456789abcdef", public_url="https://outreach.acme.com")


@pytest.mark.parametrize("bad", [
    {"secret": "change-me-long-random"}, {"secret": "short"}, {"secret": "change-me-change-me-change-me-change-me"}, {"public_url": "http://localhost:8814"}, {"public_url": "http://outreach.acme.com"},
    {"public_url": "https://localhost"}, {"public_url": "https://127.0.0.1"}, {"public_url": ""},
])
def test_unsafe_settings_block_real_sending(bad):
    assert Settings(**GOOD).can_send_for_real and Settings(**GOOD).sending_blockers() == []
    s = Settings(**{**GOOD, **bad})
    assert not s.can_send_for_real and s.sending_blockers()


def test_compose_passes_every_documented_setting_to_the_app():
    import re
    env = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["x-app-env"]
    used = set(re.findall(r'"((?:SCOUTLINE|SENDGRID|APOLLO|ANTHROPIC)_[A-Z_]+)"', "".join(p.read_text() for p in (ROOT / "app").glob("*.py"))))
    test_only = {"SCOUTLINE_EAGER", "SCOUTLINE_CASSETTE", "SCOUTLINE_LLM_MODE"}
    assert used - set(env) - test_only == set()


def test_reads_need_the_token_outside_demo_mode(db, settings):
    c = TestClient(create_app(real(settings)))
    for path in ("leads", "drafts", "activity", "stats", "icps/1"):
        assert c.get(f"/api/{path}").status_code == 401
        assert c.get(f"/api/{path}", headers=TOKEN).status_code in (200, 404)
    assert c.get("/api/status").status_code == 200


def test_real_mode_refuses_to_start_without_a_token(db, settings):
    with pytest.raises(RuntimeError, match="SCOUTLINE_API_TOKEN"):
        with TestClient(create_app(real(settings, api_token=""))):
            pass


# --- send limits -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("limits", [{"daily_send_cap": 1}, {"min_send_interval_s": 600}])
def test_two_workers_cannot_pass_the_send_limits_together(db, settings, limits):
    drafts = seed(db, settings, 2)
    deliverable(db)
    for d in drafts:
        review.approve(db, d["id"])
    m = FakeSendGrid(delay=0.3)
    ts = [threading.Thread(target=send_draft, args=(db, real(settings, **limits), d["id"], m)) for d in drafts]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(m.sent) == 1
    assert sorted(r["status"] for r in db.all("SELECT status FROM drafts")) == ["approved", "sent"]


def test_a_dry_run_is_not_recorded_as_a_real_send(db, settings):
    d = seed(db, settings)[0]
    review.approve(db, d["id"])
    assert send_draft(db, settings, d["id"], DryRunMailer())[0] == "dry_run"
    assert db.one("SELECT status FROM drafts")["status"] == "dry_run"
    assert not recently_contacted(db, db.one("SELECT company_domain FROM leads")["company_domain"], 30)


# --- recovery and retries ------------------------------------------------------------------------------------------------
def test_interrupted_work_is_recovered(db, settings):
    ids = source_leads(db, settings, create_icp(db, ICP(offer=OFFER, wanted=2)), SampleSource())
    process_lead(db, settings, ids[1], DemoLLM(), SampleWeb())
    db.run("UPDATE leads SET status = 'researching' WHERE id = %s", (ids[0],))
    db.run("UPDATE drafts SET status = 'sending', approved_at = now()")
    assert recover_stuck(db) == {"leads": [], "icps": [], "drafts": 0}  # too recent: may still be running
    db.run("UPDATE leads SET created_at = now() - interval '1 hour'")
    db.run("UPDATE events SET at = now() - interval '1 hour'")
    db.run("UPDATE drafts SET approved_at = now() - interval '1 hour'")
    out = recover_stuck(db)
    assert out["leads"] == [ids[0]] and out["drafts"] == 1
    assert process_lead(db, settings, ids[0], DemoLLM(), SampleWeb()) == "drafted"
    row = db.one("SELECT status, error FROM drafts WHERE lead_id = %s", (ids[1],))
    assert row["status"] == "failed" and "may have been delivered" in row["error"]


def test_a_lead_that_keeps_crashing_is_given_up_on(db, settings):
    lead = source_leads(db, settings, create_icp(db, ICP(offer=OFFER, wanted=1)), SampleSource())[0]
    for _ in range(3):
        db.event("research_started", lead_id=lead)
    db.run("UPDATE leads SET status = 'researching', created_at = now() - interval '1 hour'")
    db.run("UPDATE events SET at = now() - interval '1 hour'")
    assert recover_stuck(db)["leads"] == []
    assert db.one("SELECT status FROM leads")["status"] == "failed"


def test_a_lost_search_is_queued_again(db, settings):
    icp = create_icp(db, ICP(offer=OFFER, wanted=1))
    db.run("UPDATE icps SET created_at = now() - interval '1 hour'")
    assert recover_stuck(db)["icps"] == [icp]


def test_two_workers_cannot_research_the_same_lead(db, settings):
    lead = source_leads(db, settings, create_icp(db, ICP(offer=OFFER, wanted=1)), SampleSource())[0]
    ts = [threading.Thread(target=process_lead, args=(db, settings, lead, DemoLLM(), SampleWeb())) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert db.one("SELECT COUNT(*) AS n FROM drafts")["n"] == 1


def test_sendgrid_rate_limit_keeps_the_draft_approved(db, settings):
    d = seed(db, settings)[0]
    deliverable(db)
    review.approve(db, d["id"])
    assert send_draft(db, real(settings), d["id"], FakeSendGrid(MailerBusy("429")))[0] == "approved"
    assert db.one("SELECT status FROM drafts")["status"] == "approved"
    m = FakeSendGrid()
    assert drain(db, real(settings), m)["sent"] == 1 and len(m.sent) == 1
    sg = SendGridMailer(settings, client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429))))
    with pytest.raises(MailerBusy, match="rate limit"):
        sg.send(Message("x@acme.com", "X", "S", "B", "me@mine.com", "Me"))


def test_failed_leads_and_drafts_can_be_retried(db, settings):
    s = real(settings)
    queued = []
    c = TestClient(create_app(s, enqueue_lead=queued.append))
    run_icp_sync(db, s, create_icp(db, ICP(offer=OFFER, wanted=1)), None, SampleWeb(), SampleSource())  # no model: fails
    lead = db.one("SELECT id FROM leads")["id"]
    assert c.post(f"/api/leads/{lead}/retry").status_code == 401
    assert c.post(f"/api/leads/{lead}/retry", headers=TOKEN).status_code == 200 and queued == [lead]
    assert c.post(f"/api/leads/{lead}/retry", headers=TOKEN).status_code == 409
    process_lead(db, s, lead, DemoLLM(), SampleWeb())
    deliverable(db)
    d = db.one("SELECT id FROM drafts")["id"]
    review.approve(db, d)
    assert send_draft(db, s, d, FakeSendGrid(MailerError("500")))[0] == "failed"
    assert c.post(f"/api/drafts/{d}/retry", headers=TOKEN).json()["status"] == "pending"  # needs a fresh approval
    assert db.one("SELECT approved_at FROM drafts")["approved_at"] is None


def anthropic(replies, **kw):
    seen = []

    def post(url, **k):
        seen.append(k["json"])
        r = replies[min(len(seen), len(replies)) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    s = Settings(**{**dict(anthropic_key="k", demo_mode=False, cassette="", llm_mode="auto"), **kw})
    return AnthropicLLM(s, post=post, sleep=lambda _s: None), seen


OK = httpx.Response(200, json={"content": [{"type": "text", "text": "hi"}], "usage": {"input_tokens": 1, "output_tokens": 1}, "stop_reason": "end_turn"})


@pytest.mark.parametrize("first", [httpx.Response(429), httpx.Response(529), httpx.Response(500), httpx.ReadTimeout("slow")])
def test_temporary_model_errors_are_retried(first):
    llm, seen = anthropic([first, OK])
    assert llm.chat("draft", "s", []).text == "hi" and len(seen) == 2


def test_permanent_model_errors_are_not_retried_and_no_sampling_parameter_is_sent():
    llm, seen = anthropic([httpx.Response(400, text="temperature is bad")])
    with pytest.raises(LLMError):
        llm.chat("draft", "s", [])
    assert len(seen) == 1 and "temperature" not in seen[0]


def test_research_and_drafts_run_on_sonnet_5_6_without_settings_it_rejects(monkeypatch):
    for role in ("RESEARCH", "DRAFT", "FAST"):
        monkeypatch.delenv(f"SCOUTLINE_{role}_MODEL", raising=False)
    llm, seen = anthropic([OK])
    for role in ("research", "draft", "fast"):
        llm.chat(role, "s", [])
    assert [p["model"] for p in seen] == ["claude-sonnet-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"]
    assert not any("thinking" in p or "tool_choice" in p for p in seen)  # 5.6 rejects turning thinking off and forced tools


def test_compose_and_code_agree_on_the_default_models(monkeypatch):
    env = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["x-app-env"]
    for role in ("research", "draft", "fast"):
        name = f"SCOUTLINE_{role.upper()}_MODEL"
        monkeypatch.delenv(name, raising=False)
        assert env[name] == f"${{{name}:-{getattr(Settings(), role + '_model')}}}"


@pytest.mark.parametrize("reason", ["max_tokens", "refusal"])
def test_cut_off_or_refused_replies_are_errors(reason):
    llm, _ = anthropic([httpx.Response(200, json={"content": [], "usage": {}, "stop_reason": reason})])
    with pytest.raises(LLMError):
        llm.chat("draft", "s", [])


def test_a_model_without_a_known_price_is_refused_while_there_is_a_cost_ceiling():
    llm, seen = anthropic([OK], draft_model="claude-future-9")
    with pytest.raises(LLMError, match="price"):
        llm.chat("draft", "s", [])
    assert seen == []


# --- smaller bugs ---------------------------------------------------------------------------------------------------------
def test_non_ascii_tokens_are_rejected_not_a_server_error(db, settings):
    c = TestClient(create_app(settings), raise_server_exceptions=False)
    assert c.get("/u/a.%C3%A9").status_code == 200 and c.post("/u/a.%C3%A9").status_code == 400
    c = TestClient(create_app(real(settings)), raise_server_exceptions=False)
    assert c.post("/api/drain", headers={"X-API-Token": "é".encode("latin-1")}).status_code == 401


def test_opting_out_is_not_counted_as_an_approval(db, settings):
    d = seed(db, settings)[0]
    email = db.one("SELECT email FROM leads WHERE id = %s", (d["lead_id"],))["email"]
    TestClient(create_app(settings)).post(f"/u/{make_token(settings, email)}")
    assert db.one("SELECT status FROM drafts WHERE id = %s", (d["id"],))["status"] == "suppressed"
    assert review.stats(db)["review"]["reviewed"] == 0


@pytest.mark.parametrize("given,stored", [("https://www.Acme.com/about", "acme.com"), ("@acme.com", "acme.com"), (" acme.com ", "acme.com")])
def test_suppressed_domains_are_cleaned(db, settings, given, stored):
    c = TestClient(create_app(settings))
    assert c.post("/api/suppressions", json={"domain": given}).status_code == 200
    assert db.one("SELECT domain FROM suppressions")["domain"] == stored


@pytest.mark.parametrize("bad", [{"domain": "not a domain"}, {"email": "nope"}])
def test_unusable_suppressions_are_refused(db, settings, bad):
    assert TestClient(create_app(settings)).post("/api/suppressions", json=bad).status_code == 422


def test_a_subdomain_of_a_suppressed_domain_is_suppressed_too(db, settings):
    from app.pipeline import is_suppressed
    db.run("INSERT INTO suppressions (domain, reason) VALUES ('acme.com', 'asked')")
    assert is_suppressed(db, "a@mail.acme.com") == "asked" and is_suppressed(db, "a@notacme.com") is None
