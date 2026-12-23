import os

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.demo_llm import DemoLLM
from app.pipeline import run_icp_sync
from app.sending import make_token
from app.sources import SampleSource
from app.web import SampleWeb

ICP = {"name": "Logistics VPs", "industry": "logistics", "min_size": 50, "max_size": 400, "titles": ["VP", "Head"],
       "offer": "we help logistics teams cut manual dispatch work with an AI scheduling assistant", "wanted": 3}


def inline_enqueue(db, settings):
    def enqueue(icp_id):
        run_icp_sync(db, settings, icp_id, DemoLLM(), SampleWeb(), SampleSource())
    return enqueue


@pytest.fixture
def demo(db, settings):
    return TestClient(create_app(settings, enqueue_icp=inline_enqueue(db, settings)))


@pytest.fixture
def locked(db, settings):
    """Not demo mode: writes need the token. (Sample source still serves leads; nothing can be sent without credentials.)"""
    s = Settings(**{**settings.__dict__, "demo_mode": False, "api_token": "s3cret"})
    return TestClient(create_app(s, enqueue_icp=inline_enqueue(db, s)))


def test_status_explains_the_sandbox(demo):
    st = demo.get("/api/status").json()
    assert st["demo_mode"] and st["mailer"] == "dry-run" and st["real_sending"] is False and "rule-based" in st["model"]
    assert st["sources"].startswith("sample") and st["limits"]["daily_send_cap"] == 100
    assert any("demo mode" in b for b in st["sending_blockers"])
    assert demo.get("/healthz").json() == {"status": "ok"}


def test_demo_flow_icp_to_queue_to_approval_to_dry_run_send(demo):
    icp_id = demo.post("/api/icps", json=ICP).json()["id"]
    icp = demo.get(f"/api/icps/{icp_id}").json()
    assert icp["status"] == "done" and icp["found"] == 3 and icp["lead_counts"] == {"drafted": 3}
    queue = demo.get("/api/drafts", params={"status": "pending"}).json()
    assert len(queue) == 3
    d = queue[0]
    assert d["checks"]["passed"] and d["facts"] and d["claims"] and d["lead"]["company_name"]
    assert set(d["lead"]) == {"id", "first_name", "last_name", "title", "email", "company_name", "company_domain", "company_size", "industry", "source"}
    ok = demo.post(f"/api/drafts/{d['id']}/approve", json={}).json()
    assert ok["status"] == "approved" and ok["send_status"] == "dry_run" and ok["mailer"] == "dry-run"
    assert demo.post(f"/api/drafts/{d['id']}/approve", json={}).status_code == 409
    assert demo.post(f"/api/drafts/{queue[1]['id']}/reject", json={"reason": "off topic"}).json()["status"] == "rejected"
    kinds = {e["kind"] for e in demo.get("/api/activity").json()}
    assert {"lead_added", "researched", "drafted", "approved", "dry_run_sent", "rejected"} <= kinds
    stats = demo.get("/api/stats").json()
    assert stats["review"]["reviewed"] == 2 and stats["drafts"]["dry_run"] == 1 and stats["per_lead"]["measured"] == 3


def test_edit_reruns_the_checker_and_blocks_a_made_up_claim(demo):
    demo.post("/api/icps", json=ICP)
    d = demo.get("/api/drafts").json()[0]
    bad = demo.post(f"/api/drafts/{d['id']}/edit", json={"subject": d["subject"], "body": d["body"].replace("Best,", "We saved clients 90 percent. Best,")}).json()
    assert bad["checks"]["passed"] is False and bad["edited"] is True
    assert demo.post(f"/api/drafts/{d['id']}/approve", json={}).status_code == 409
    assert demo.post(f"/api/drafts/{d['id']}/approve", json={"override": True}).status_code == 200


def test_validation_of_icp_input(demo):
    assert demo.post("/api/icps", json={**ICP, "offer": "short"}).status_code == 422
    assert demo.post("/api/icps", json={**ICP, "wanted": 500}).status_code == 422
    assert demo.post("/api/icps", json={**ICP, "min_size": -1}).status_code == 422


def test_writes_need_the_token_outside_demo_mode(locked):
    assert locked.post("/api/icps", json=ICP).status_code == 401
    assert locked.post("/api/icps", json=ICP, headers={"X-API-Token": "wrong"}).status_code == 401
    assert locked.get("/api/drafts").status_code == 401
    ok = locked.post("/api/icps", json=ICP, headers={"X-API-Token": "s3cret"})
    assert ok.status_code == 200
    d = locked.get("/api/drafts", headers={"X-API-Token": "s3cret"}).json()[0]
    for path in ("approve", "reject", "edit"):
        r = locked.post(f"/api/drafts/{d['id']}/{path}", json={"subject": "x", "body": "y"})
        assert r.status_code == 401
    assert locked.post("/api/suppressions", json={"email": "a@b.com"}).status_code == 401
    assert locked.post("/api/drain").status_code == 401


def test_approving_in_locked_mode_without_credentials_still_cannot_send(locked, db):
    locked.post("/api/icps", json=ICP, headers={"X-API-Token": "s3cret"})
    d = locked.get("/api/drafts", headers={"X-API-Token": "s3cret"}).json()[0]
    r = locked.post(f"/api/drafts/{d['id']}/approve", json={}, headers={"X-API-Token": "s3cret"}).json()
    assert r["mailer"] == "dry-run" and r["send_status"] == "dry_run"  # no SendGrid key => dry run, nothing delivered
    assert db.one("SELECT provider FROM drafts WHERE id = %s", (d["id"],))["provider"] == "dry-run"


def test_optout_page_and_one_click_post(demo, db, settings):
    demo.post("/api/icps", json=ICP)
    d = demo.get("/api/drafts").json()[0]
    email = d["lead"]["email"]
    token = make_token(settings, email, db.one("SELECT workspace FROM leads WHERE id = %s", (d["lead_id"],))["workspace"])
    page = demo.get(f"/u/{token}")
    assert page.status_code == 200 and email in page.text and "Confirm opt-out" in page.text
    assert db.all("SELECT * FROM suppressions") == []  # a GET (link scanner) must not unsubscribe anyone
    done = demo.post(f"/u/{token}")
    assert done.status_code == 200 and "will not receive" in done.text
    assert db.one("SELECT email FROM suppressions")["email"] == email
    assert db.one("SELECT status FROM drafts WHERE id = %s", (d["id"],))["status"] == "suppressed"
    assert "not valid" in demo.get("/u/forged.token").text
    assert demo.post("/u/forged.token").status_code == 400
    again = demo.post(f"/api/drafts/{d['id']}/approve", json={})
    assert again.status_code == 409


def test_manual_suppression_blocks_future_leads(demo, db):
    assert demo.post("/api/suppressions", json={"domain": "harborline.example", "reason": "customer"}).status_code == 200
    demo.post("/api/icps", json={**ICP, "industry": "logistics", "wanted": 6})
    assert all("harborline" not in r["email"] for r in db.all("SELECT email FROM leads"))
    assert demo.post("/api/suppressions", json={}).status_code == 422


def test_demo_reset_clears_everything_and_only_exists_in_demo(demo, locked, db):
    demo.post("/api/icps", json=ICP)
    assert demo.post("/api/demo/reset").json() == {"ok": True}
    assert db.one("SELECT COUNT(*) AS n FROM leads")["n"] == 0
    assert locked.post("/api/demo/reset").status_code == 404


def test_demo_search_rate_limit(db, settings):
    c = TestClient(create_app(settings, enqueue_icp=lambda i: None))
    codes = [c.post("/api/icps", json=ICP).status_code for _ in range(8)]
    assert codes == [200] * 6 + [429, 429]
