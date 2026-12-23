import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import review
from app.config import Settings
from app.demo_llm import DemoLLM
from app.llm import LLMError, ScriptedLLM
from app.mailer import DryRunMailer, MailerError, Message, SendGridMailer
from app.pipeline import create_icp, process_lead, run_icp_sync, source_leads
from app.sending import (compose, drain, make_token, send_allowed, send_draft, suppress, unsubscribe_url,
                         verify_token)
from app.sources import Candidate, ICP, SampleSource
from app.web import SampleWeb

OFFER = "we help logistics teams cut manual dispatch work with an AI scheduling assistant"


def run(db, settings, **icp):
    icp_id = create_icp(db, ICP(name="t", offer=OFFER, wanted=icp.pop("wanted", 3), **icp))
    ids = run_icp_sync(db, settings, icp_id, DemoLLM(), SampleWeb(), SampleSource())
    return icp_id, ids


def first_draft(db):
    return db.one("SELECT * FROM drafts ORDER BY id LIMIT 1")


# --- pipeline -------------------------------------------------------------------------------------------------------
def test_icp_to_drafts_end_to_end(db, settings):
    icp_id, ids = run(db, settings, industry="logistics", wanted=3)
    assert len(ids) == 3
    assert db.one("SELECT status, found FROM icps WHERE id = %s", (icp_id,)) == {"status": "done", "found": 3}
    drafts = db.all("SELECT * FROM drafts")
    assert len(drafts) == 3 and all(d["status"] == "pending" and d["checks"]["passed"] for d in drafts)
    lead = db.one("SELECT * FROM leads WHERE id = %s", (ids[0],))
    assert lead["status"] == "drafted" and lead["total_ms"] > 0 and lead["research_ms"] > 0 and lead["draft_ms"] is not None
    brief = db.one("SELECT * FROM briefs WHERE lead_id = %s", (ids[0],))
    assert len(brief["facts"]) >= 2 and all(f["source_url"] in brief["pages"] for f in brief["facts"])
    kinds = [e["kind"] for e in db.all("SELECT kind FROM events ORDER BY id")]
    assert {"icp_created", "lead_added", "researched", "drafted"} <= set(kinds)


def test_every_claim_in_every_draft_traces_to_a_source_link(db, settings):
    run(db, settings, wanted=8)
    for d in db.all("SELECT d.*, b.facts FROM drafts d JOIN briefs b ON b.lead_id = d.lead_id"):
        facts = {f["id"]: f for f in d["facts"]}
        assert d["claims"], "a draft with no sourced claim is not personalised"
        for c in d["claims"]:
            assert c["sentence"] in d["body"]
            assert c["fact_ids"] and all(i in facts and facts[i]["source_url"].startswith("https://") for i in c["fact_ids"])


def test_duplicates_are_not_added_twice(db, settings):
    run(db, settings, industry="logistics", wanted=3)
    _, ids2 = run(db, settings, industry="logistics", wanted=3)
    emails = [r["email"] for r in db.all("SELECT email FROM leads")]
    assert len(emails) == len(set(emails)) == 6  # the second run found 3 different leads
    assert any(e["detail"]["reason"].startswith("duplicate") for e in db.all("SELECT detail FROM events WHERE kind = 'lead_rejected'"))


def test_free_mail_and_suppressed_leads_are_rejected_before_storage(db, settings):
    class Src:
        def find(self, icp, limit):
            return [Candidate("t", "1", "A", "B", "CEO", "a@gmail.com", "GmailCo", "gmailco.com"),
                    Candidate("t", "2", "C", "D", "CEO", "c@blocked.com", "Blocked", "blocked.com"),
                    Candidate("t", "3", "E", "F", "CEO", "e@fine.com", "Fine", "fine.com")]
    db.run("INSERT INTO suppressions (domain, reason) VALUES ('blocked.com', 'asked not to be contacted')")
    icp_id = create_icp(db, ICP(offer=OFFER, wanted=5))
    ids = source_leads(db, settings, icp_id, Src())
    assert len(ids) == 1 and db.one("SELECT email FROM leads")["email"] == "e@fine.com"
    reasons = [e["detail"]["reason"] for e in db.all("SELECT detail FROM events WHERE kind = 'lead_rejected'")]
    assert any("personal mailbox" in r for r in reasons) and any("suppressed" in r for r in reasons)


def test_a_lead_without_verifiable_facts_is_skipped_not_given_a_generic_email(db, settings):
    class Barren(SampleWeb):
        def fetch(self, url):
            from app.web import Page
            return Page(url=url, title="x", text="We are a company. We do things.", links=[])

        def news(self, query, limit=5):
            return []
    icp_id = create_icp(db, ICP(offer=OFFER, wanted=1))
    ids = source_leads(db, settings, icp_id, SampleSource())
    assert process_lead(db, settings, ids[0], DemoLLM(), Barren()) == "skipped"
    assert db.all("SELECT * FROM drafts") == [] and "verifiable" in db.one("SELECT error FROM leads")["error"]


def test_one_failing_lead_does_not_stop_the_batch(db, settings):
    calls = {"n": 0}

    class Flaky:
        def chat(self, role, system, messages, tools=None, max_tokens=1500):
            calls["n"] += 1
            if calls["n"] <= 1:
                raise LLMError("model exploded")
            return DemoLLM().chat(role, system, messages, tools, max_tokens)
    icp_id = create_icp(db, ICP(offer=OFFER, wanted=3))
    ids = run_icp_sync(db, settings, icp_id, Flaky(), SampleWeb(), SampleSource())
    statuses = sorted(r["status"] for r in db.all("SELECT status FROM leads"))
    assert statuses == ["drafted", "drafted", "failed"] and len(ids) == 3
    assert "model exploded" in db.one("SELECT error FROM leads WHERE status = 'failed'")["error"]


def test_no_model_means_failed_leads_with_a_clear_reason(db, settings):
    icp_id = create_icp(db, ICP(offer=OFFER, wanted=1))
    run_icp_sync(db, settings, icp_id, None, SampleWeb(), SampleSource())
    assert "ANTHROPIC_API_KEY" in db.one("SELECT error FROM leads")["error"]


def test_cost_ceiling_stops_a_runaway_lead(db, settings):
    from app.llm import Response
    expensive = ScriptedLLM(lambda *a: "x")
    orig = expensive.chat

    def pricey(*a, **k):
        r = orig(*a, **k)
        r.cost_usd = 0.08
        r.content = [{"type": "tool_use", "id": "t", "name": "fetch_page", "input": {"url": "https://harborline.example/"}}]
        return r
    expensive.chat = pricey
    icp_id = create_icp(db, ICP(offer=OFFER, wanted=1))
    ids = source_leads(db, settings, icp_id, SampleSource())
    assert process_lead(db, settings, ids[0], expensive, SampleWeb()) == "failed"
    row = db.one("SELECT error, cost_usd FROM leads")
    assert "cost ceiling" in row["error"] and float(row["cost_usd"]) >= 0.10


# --- review ---------------------------------------------------------------------------------------------------------
def test_approve_requires_a_pending_draft_and_blocks_flagged_ones_without_override(db, settings):
    run(db, settings, wanted=1)
    d = first_draft(db)
    review.edit(db, d["id"], d["subject"], d["body"].replace("Best,", "We grew revenue by 47 percent last year. Best,"))
    with pytest.raises(review.ReviewError, match="blocked"):
        review.approve(db, d["id"])
    assert review.approve(db, d["id"], override=True)["status"] == "approved"
    with pytest.raises(review.ReviewError, match="only pending"):
        review.approve(db, d["id"])
    assert db.one("SELECT edited FROM drafts WHERE id = %s", (d["id"],))["edited"] is True
    assert db.one("SELECT original_body FROM drafts WHERE id = %s", (d["id"],))["original_body"] == d["body"]


def test_reject_and_stats(db, settings):
    run(db, settings, wanted=3)
    ids = [r["id"] for r in db.all("SELECT id FROM drafts ORDER BY id")]
    review.approve(db, ids[0])
    review.reject(db, ids[1], "too generic")
    d = db.one("SELECT * FROM drafts WHERE id = %s", (ids[2],))
    review.edit(db, ids[2], d["subject"], d["body"] + "\nP.S. thanks!")
    review.approve(db, ids[2])
    s = review.stats(db)
    assert s["review"] == {"reviewed": 3, "approved_without_edits": 1, "approved_after_edits": 1, "rejected": 1,
                           "approval_without_edits_rate": 0.333}
    assert s["per_lead"]["measured"] == 3 and s["per_lead"]["avg_cost_usd"] == 0 and s["per_lead"]["p95_seconds"] < 60


# --- sending: nothing leaves without approval, and the compliance rules hold ----------------------------------------------
def approved_draft(db, settings):
    run(db, settings, wanted=1)
    d = first_draft(db)
    review.approve(db, d["id"])
    return db.one("SELECT * FROM drafts WHERE id = %s", (d["id"],))


def test_a_pending_draft_cannot_be_sent(db, settings):
    run(db, settings, wanted=1)
    d = first_draft(db)
    mailer = DryRunMailer()
    status, detail = send_draft(db, settings, d["id"], mailer)
    assert status == "suppressed" and "not approved" in detail and mailer.outbox == []


def test_approved_draft_is_sent_once_with_optout_address_and_headers(db, settings):
    d = approved_draft(db, settings)
    mailer = DryRunMailer()
    assert send_draft(db, settings, d["id"], mailer)[0] == "dry_run"
    assert send_draft(db, settings, d["id"], mailer)[0] in ("skipped", "suppressed")  # no double send
    assert len(mailer.outbox) == 1
    msg = mailer.outbox[0]
    assert "opt out here: https://scoutline.test/u/" in msg.text and "postal address not configured" in msg.text
    assert msg.headers["List-Unsubscribe"].startswith("<https://scoutline.test/u/") and msg.headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    row = db.one("SELECT status, provider, sent_at FROM drafts WHERE id = %s", (d["id"],))
    assert row["status"] == "dry_run" and row["provider"] == "dry-run" and row["sent_at"]
    assert db.one("SELECT COUNT(*) AS n FROM events WHERE kind = 'dry_run_sent'")["n"] == 1


def test_optout_tokens_are_signed(settings):
    token = make_token(settings, "Jane@Acme.com")
    assert verify_token(settings, token) == "jane@acme.com"
    assert verify_token(settings, token[:-2] + "00") is None
    assert verify_token(settings, "garbage") is None
    other = Settings(secret="a-different-secret")
    assert verify_token(other, token) is None
    assert unsubscribe_url(settings, "a@b.com").startswith("https://scoutline.test/u/")


def test_suppressed_recipient_is_never_emailed(db, settings):
    d = approved_draft(db, settings)
    lead = db.one("SELECT email FROM leads")
    suppress(db, "opted out", email=lead["email"])
    db.run("UPDATE drafts SET status = 'approved'")  # even if a draft slipped through
    mailer = DryRunMailer()
    status, detail = send_draft(db, settings, d["id"], mailer)
    assert status == "suppressed" and "suppressed" in detail and mailer.outbox == []
    assert db.one("SELECT COUNT(*) AS n FROM events WHERE kind = 'send_blocked'")["n"] == 1


def test_daily_cap_leaves_the_draft_approved_for_later(db, settings):
    capped = Settings(**{**settings.__dict__, "daily_send_cap": 1})
    run(db, capped, wanted=2)
    ids = [r["id"] for r in db.all("SELECT id FROM drafts ORDER BY id")]
    for i in ids:
        review.approve(db, i)
    mailer = DryRunMailer()
    out = drain(db, capped, mailer)
    assert out == {"sent": 1, "blocked": 0, "failed": 0, "waiting": 1}
    assert db.one("SELECT status FROM drafts WHERE id = %s", (ids[1],))["status"] == "approved"


def test_real_sends_respect_the_minimum_interval_and_company_cooldown(db, settings):
    real = Settings(**{**settings.__dict__, "min_send_interval_s": 600, "demo_mode": False})
    run(db, settings, industry="logistics", wanted=3)
    ids = [r["id"] for r in db.all("SELECT id FROM drafts ORDER BY id")]
    for i in ids:
        review.approve(db, i)
    db.run("UPDATE leads SET email = replace(email, '.example', '.com'), email_domain = replace(email_domain, '.example', '.com')")
    lead = db.one("SELECT * FROM leads ORDER BY id LIMIT 1")
    draft = db.one("SELECT * FROM drafts ORDER BY id LIMIT 1")
    assert send_allowed(db, real, lead, draft, real=True)[0] is True
    db.event("sent", lead_id=lead["id"], draft_id=draft["id"])
    ok, reason, retry = send_allowed(db, real, lead, draft, real=True)
    assert not ok and retry and "minimum interval" in reason
    db.run("UPDATE events SET at = %s", (datetime.now(timezone.utc) - timedelta(hours=1),))
    assert send_allowed(db, real, lead, draft, real=True)[0] is True
    db.run("UPDATE drafts SET status = 'sent', sent_at = now() WHERE id = %s", (ids[1],))
    db.run("UPDATE leads SET company_domain = (SELECT company_domain FROM leads WHERE id = %s) WHERE id <> %s",
           (db.one("SELECT lead_id FROM drafts WHERE id = %s", (ids[1],))["lead_id"],) * 2)
    other = db.one("SELECT l.* FROM leads l JOIN drafts d ON d.lead_id = l.id WHERE d.id = %s", (ids[0],))
    ok, reason, retry = send_allowed(db, real, other, db.one("SELECT * FROM drafts WHERE id = %s", (ids[0],)), real=True)
    assert not ok and not retry and "last 30 days" in reason


def test_reserved_test_domains_cannot_be_delivered_for_real(db, settings):
    d = approved_draft(db, settings)
    lead = db.one("SELECT * FROM leads")
    real = Settings(**{**settings.__dict__, "demo_mode": False})
    ok, reason, _ = send_allowed(db, real, lead, d, real=True)
    assert not ok and "reserved" in reason
    assert send_allowed(db, settings, lead, d, real=False)[0] is True  # a dry run may record it


def test_real_sending_needs_every_credential(settings):
    s = Settings(sending_enabled=True, sendgrid_key="k", from_email="a@b.com", from_name="A", postal_address="1 Main St", api_token="t", secret="r" * 32, public_url="https://scoutline.acme.com")
    assert s.can_send_for_real and s.sending_blockers() == []
    for missing in ("sendgrid_key", "from_email", "from_name", "postal_address", "api_token"):
        broken = Settings(**{**s.__dict__, missing: ""})
        assert not broken.can_send_for_real and broken.sending_blockers()
    assert not Settings(**{**s.__dict__, "demo_mode": True}).can_send_for_real
    assert not Settings(**{**s.__dict__, "sending_enabled": False}).can_send_for_real
    assert not Settings(**{**s.__dict__, "secret": "scoutline-demo-secret-change-me"}).can_send_for_real


def test_sendgrid_payload_and_error_handling(db, settings):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers["Authorization"]
        return httpx.Response(202, headers={"X-Message-Id": "sg-123"})
    real = Settings(**{**settings.__dict__, "sendgrid_key": "KEY", "from_email": "me@mine.com", "from_name": "Me", "postal_address": "1 Main St, Town"})
    sg = SendGridMailer(real, client=httpx.Client(transport=httpx.MockTransport(handler)))
    mid = sg.send(Message("x@acme.com", "X", "Subj", "Body", "me@mine.com", "Me", {"List-Unsubscribe": "<https://u>"}))
    p = seen["body"]
    assert mid == "sg-123" and seen["auth"] == "Bearer KEY" and p["from"]["email"] == "me@mine.com" and p["headers"]["List-Unsubscribe"] == "<https://u>"
    assert p["tracking_settings"]["click_tracking"]["enable"] is False and p["mail_settings"]["sandbox_mode"]["enable"] is False
    for code, text in ((401, "rejected"), (429, "rate limit"), (500, "500")):
        bad = SendGridMailer(real, client=httpx.Client(transport=httpx.MockTransport(lambda r, c=code: httpx.Response(c, text="no"))))
        with pytest.raises(MailerError, match=text):
            bad.send(Message("x@acme.com", "X", "S", "B", "me@mine.com", "Me"))


def test_a_provider_failure_is_recorded_not_raised(db, settings):
    d = approved_draft(db, settings)

    class Boom:
        name = "sendgrid"

        def send(self, msg):
            raise MailerError("SendGrid returned 500")
    real = Settings(**{**settings.__dict__, "demo_mode": False})
    db.run("UPDATE leads SET email = replace(email, '.example', '.com'), email_domain = replace(email_domain, '.example', '.com')")
    status, detail = send_draft(db, real, d["id"], Boom())
    assert status == "failed" and "500" in detail
    assert db.one("SELECT status, error FROM drafts WHERE id = %s", (d["id"],))["status"] == "failed"
    assert db.one("SELECT COUNT(*) AS n FROM events WHERE kind = 'send_failed'")["n"] == 1
