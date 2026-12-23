"""Sandbox visitors are private from each other; real mode stays one workspace."""
import hashlib
import hmac
import sys
import threading
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import review
from app.api import create_app
from app.config import Settings
from app.db import DB
from app.demo_llm import DemoLLM
from app.pipeline import run_icp_sync
from app.sending import make_token, read_token, verify_token
from app.sources import SampleSource
from app.web import SampleWeb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ui"))
import visitor  # noqa: E402

SEARCH = {"name": "x", "industry": "logistics", "min_size": 50, "max_size": 400, "titles": ["VP", "Head"],
          "offer": "we help logistics teams cut manual dispatch work with an AI scheduling assistant", "wanted": 3}


@pytest.fixture
def client(db, settings):
    def make(s=settings):
        return TestClient(create_app(s, enqueue_icp=lambda i: run_icp_sync(db, s, i, DemoLLM(), SampleWeb(), SampleSource()),
                                     enqueue_lead=lambda i: None))
    return make


def as_(settings, ws, ip="1.1.1.1"):
    return visitor.headers(ip, settings.secret, ws)


def test_two_visitors_do_not_see_or_change_each_others_work(client, settings, db):
    c, a, b = client(), as_(settings, "a" * 16), as_(settings, "b" * 16)
    first = c.post("/api/icps", json=SEARCH, headers=a).json()["id"]
    second = c.post("/api/icps", json=SEARCH, headers=b).json()["id"]
    assert c.get(f"/api/icps/{first}", headers=a).json()["lead_counts"] == {"drafted": 3}  # b's identical search took nothing away
    assert c.get(f"/api/icps/{second}", headers=b).json()["lead_counts"] == {"drafted": 3}
    assert {x["email"] for x in c.get("/api/leads", headers=a).json()} == {x["email"] for x in c.get("/api/leads", headers=b).json()}
    assert c.get(f"/api/icps/{first}", headers=b).status_code == 404
    assert c.get("/api/leads", params={"icp_id": first}, headers=b).json() == []
    assert c.get("/api/drafts", params={"icp_id": first}, headers=b).json() == []
    assert len(c.get("/api/drafts", headers=b).json()) == 3
    d = c.get("/api/drafts", headers=a).json()[0]
    for path in ("approve", "reject", "edit", "retry"):
        assert c.post(f"/api/drafts/{d['id']}/{path}", json={"subject": "x", "body": "y"}, headers=b).status_code == 404, path
    db.run("UPDATE leads SET status = 'failed' WHERE id = %s", (d["lead_id"],))
    assert c.post(f"/api/leads/{d['lead_id']}/retry", headers=b).status_code == 404
    assert c.post(f"/api/leads/{d['lead_id']}/retry", headers=a).status_code == 200
    assert c.post(f"/api/drafts/{d['id']}/approve", json={}, headers=a).json()["send_status"] == "dry_run"
    assert c.get("/api/stats", headers=a).json()["review"]["reviewed"] == 1
    other = c.get("/api/stats", headers=b).json()
    assert other["review"]["reviewed"] == 0 and other["leads"] == {"drafted": 3} and other["per_lead"]["measured"] == 3
    kinds = [e["kind"] for e in c.get("/api/activity", headers=b).json()]
    assert "approved" not in kinds and "icp_created" in kinds and kinds.count("lead_added") == 3


def test_reset_clears_only_the_callers_workspace(client, settings, db):
    c, a, b = client(), as_(settings, "a" * 16), as_(settings, "b" * 16)
    for h in (a, b):
        c.post("/api/icps", json=SEARCH, headers=h)
        c.post("/api/suppressions", json={"email": "x@y.com"}, headers=h)
    assert c.post("/api/demo/reset", headers=a).status_code == 200
    assert c.get("/api/leads", headers=a).json() == [] and c.get("/api/activity", headers=a).json() == []
    assert len(c.get("/api/drafts", headers=b).json()) == 3
    for table in ("icps", "leads", "events", "suppressions"):
        assert {r["workspace"] for r in db.all(f"SELECT DISTINCT workspace FROM {table}")} == {"b" * 16}, table


def test_suppression_and_optout_act_in_one_workspace(client, settings):
    c, a, b = client(), as_(settings, "a" * 16), as_(settings, "b" * 16)
    for h in (a, b):
        c.post("/api/icps", json=SEARCH, headers=h)
    email = c.get("/api/drafts", headers=a).json()[0]["lead"]["email"]
    assert c.post(f"/u/{make_token(settings, email, 'a' * 16)}").status_code == 200
    left = lambda h: {d["lead"]["email"] for d in c.get("/api/drafts", headers=h).json()}  # noqa: E731
    assert email not in left(a) and email in left(b)
    c.post("/api/suppressions", json={"domain": "example"}, headers=a)
    assert len(left(b)) == 3


def test_one_visitor_cannot_use_up_the_daily_cap_of_another(client, settings):
    c, a, b = client(Settings(**{**settings.__dict__, "daily_send_cap": 1})), as_(settings, "a" * 16), as_(settings, "b" * 16)
    sent = {}
    for name, h in (("a", a), ("b", b)):
        c.post("/api/icps", json=SEARCH, headers=h)
        sent[name] = [c.post(f"/api/drafts/{d['id']}/approve", json={}, headers=h).json()["send_status"] for d in c.get("/api/drafts", headers=h).json()[:2]]
    assert sent == {"a": ["dry_run", "approved"], "b": ["dry_run", "approved"]}


def test_optout_tokens_carry_the_workspace_and_old_ones_still_work(settings):
    assert read_token(settings, make_token(settings, "A@b.com", "w" * 16)) == ("a@b.com", "w" * 16)
    assert read_token(settings, make_token(settings, "a@b.com")) == ("a@b.com", "")
    assert verify_token(settings, make_token(settings, "a@b.com", "w" * 16)) == "a@b.com"


def test_a_forged_workspace_is_ignored(client, settings):
    c, a = client(), as_(settings, "a" * 16)
    c.post("/api/icps", json=SEARCH, headers=a)
    assert c.get("/api/leads", headers={**a, "X-Workspace-Sig": "0" * 64}).json() == []
    assert c.get("/api/leads", headers={"X-Workspace": "a" * 16}).json() == []
    sig = hmac.new(settings.secret.encode(), f"visitor:{'a' * 16}".encode(), hashlib.sha256).hexdigest()
    assert c.get("/api/leads", headers={"X-Workspace": "a" * 16, "X-Workspace-Sig": sig}).json() == []  # a visitor signature is not a workspace signature


def test_real_mode_is_one_workspace(client, settings, db):
    s = Settings(**{**settings.__dict__, "demo_mode": False, "api_token": "tok"})
    c, h = client(s), {"X-API-Token": "tok"}
    c.post("/api/icps", json=SEARCH, headers={**h, **as_(s, "a" * 16)})
    assert {r["workspace"] for r in db.all("SELECT workspace FROM leads")} == {""}
    assert len(c.get("/api/leads", headers={**h, **as_(s, "b" * 16)}).json()) == 3
    assert review.stats(db)["leads"] == {"drafted": 3}


OLD = """
CREATE TABLE icps (id SERIAL PRIMARY KEY, name TEXT NOT NULL, industry TEXT NOT NULL DEFAULT '', min_size INTEGER, max_size INTEGER,
  titles TEXT[] NOT NULL DEFAULT '{}', offer TEXT NOT NULL, wanted INTEGER NOT NULL DEFAULT 10, status TEXT NOT NULL DEFAULT 'queued',
  found INTEGER NOT NULL DEFAULT 0, error TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE leads (id SERIAL PRIMARY KEY, icp_id INTEGER REFERENCES icps(id) ON DELETE SET NULL, source TEXT NOT NULL, email TEXT NOT NULL,
  email_domain TEXT NOT NULL, company_name TEXT NOT NULL, company_domain TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new');
CREATE UNIQUE INDEX leads_email_uq ON leads (lower(email));
CREATE TABLE events (id BIGSERIAL PRIMARY KEY, at TIMESTAMPTZ NOT NULL DEFAULT now(), lead_id INTEGER, draft_id INTEGER, kind TEXT NOT NULL, detail JSONB NOT NULL DEFAULT '{}');
CREATE TABLE suppressions (id SERIAL PRIMARY KEY, email TEXT, domain TEXT, reason TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE UNIQUE INDEX suppressions_email_uq ON suppressions (lower(email)) WHERE email IS NOT NULL;
CREATE UNIQUE INDEX suppressions_domain_uq ON suppressions (lower(domain)) WHERE domain IS NOT NULL;
INSERT INTO leads (source, email, email_domain, company_name, company_domain) VALUES ('csv', 'A@b.com', 'b.com', 'B', 'b.com');
INSERT INTO suppressions (email, reason) VALUES ('no@b.com', 'asked');
"""


def test_an_existing_database_is_migrated_in_place_even_by_two_starts_at_once(database_url):
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS old CASCADE; CREATE SCHEMA old")
        conn.execute("SET search_path TO old")
        conn.execute(OLD)
    old = DB(database_url + "?options=-csearch_path%3Dold")
    errors = []

    def start():
        try:
            old.init()
        except Exception as exc:
            errors.append(exc)
    threads = [threading.Thread(target=start) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert old.all("SELECT email, workspace FROM leads") == [{"email": "A@b.com", "workspace": ""}]
    assert old.all("SELECT email, workspace FROM suppressions") == [{"email": "no@b.com", "workspace": ""}]
    add = "INSERT INTO leads (source, email, email_domain, company_name, company_domain, workspace) VALUES ('csv', 'a@b.com', 'b.com', 'B', 'b.com', %s)"
    assert old.run(add, ("w",)) == 1
    with pytest.raises(psycopg.errors.UniqueViolation):
        old.run(add, ("",))


def test_ui_keeps_a_valid_workspace_id_and_replaces_a_malformed_one():
    params = {}
    ws = visitor.workspace(params)
    assert len(ws) >= 16 and params["w"] == ws and visitor.workspace(params) == ws
    for bad in ("", "short", "x" * 500, "<script>aaaaaaaaaaaaaaaa"):
        params = {"w": bad}
        assert visitor.workspace(params) != bad and params["w"] == visitor.workspace(params)
