"""The public sandbox keeps working for the next visitor, limits are per visitor, and one bad CSV row does not sink the file."""
import hashlib
import hmac

from fastapi.testclient import TestClient

from app.api import create_app
from app.csv_import import parse_csv
from app.demo_llm import DemoLLM
from app.pipeline import run_icp_sync
from app.sources import SampleSource
from app.web import SampleWeb

SEARCH = {"name": "x", "industry": "logistics", "min_size": 50, "max_size": 400, "titles": ["VP", "Head"],
          "offer": "we help logistics teams cut manual dispatch work with an AI scheduling assistant", "wanted": 5}


def test_every_visitor_gets_leads_even_after_the_samples_were_used(db, settings):
    c = TestClient(create_app(settings, enqueue_icp=lambda i: run_icp_sync(db, settings, i, DemoLLM(), SampleWeb(), SampleSource())))
    for n in range(4):
        offer = f"we help logistics teams with dispatch planning, version {'abcd'[n]}"
        icp = c.post("/api/icps", json={**SEARCH, "offer": offer}).json()["id"]
        got = c.get(f"/api/icps/{icp}").json()
        assert got["found"] == 5 and got["lead_counts"] == {"drafted": 5}
        newest = c.get("/api/drafts", params={"icp_id": icp}).json()[0]
        assert f"version {'abcd'[n]}" in newest["body"]
        assert c.post(f"/api/drafts/{newest['id']}/approve", json={}).json()["send_status"] == "dry_run"


def test_real_mode_never_reuses_a_lead(db, settings):
    from app.config import Settings
    from app.pipeline import create_icp, source_leads
    from app.sources import ICP
    s = Settings(**{**settings.__dict__, "demo_mode": False})
    first = source_leads(db, s, create_icp(db, ICP(offer="x" * 20, industry="logistics", wanted=30)), SampleSource())
    db.run("UPDATE leads SET status = 'drafted'")
    assert first and source_leads(db, s, create_icp(db, ICP(offer="x" * 20, industry="logistics", wanted=30)), SampleSource()) == []


def _visitor(settings, ip):
    return {"X-Visitor": ip, "X-Visitor-Sig": hmac.new(settings.secret.encode(), f"visitor:{ip}".encode(), hashlib.sha256).hexdigest()}


def test_search_limit_is_per_visitor_behind_the_ui(db, settings):
    c = TestClient(create_app(settings, enqueue_icp=lambda i: None))
    a = [c.post("/api/icps", json=SEARCH, headers=_visitor(settings, "1.1.1.1")).status_code for _ in range(7)]
    assert a == [200] * 6 + [429]
    assert c.post("/api/icps", json=SEARCH, headers=_visitor(settings, "2.2.2.2")).status_code == 200


def test_an_unsigned_visitor_header_is_ignored(db, settings):
    c = TestClient(create_app(settings, enqueue_icp=lambda i: None))
    codes = [c.post("/api/icps", json=SEARCH, headers={"X-Visitor": f"1.1.1.{n}", "X-Visitor-Sig": "é".encode("latin-1")}).status_code for n in range(7)]
    assert codes[-1] == 429


def test_ui_signs_the_visitor_the_same_way(settings, monkeypatch):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ui"))
    import visitor
    assert visitor.headers("1.1.1.1", settings.secret) == _visitor(settings, "1.1.1.1")
    assert visitor.headers("", settings.secret) == {} and visitor.headers("1.1.1.1", "") == {}


def test_one_malformed_website_rejects_only_that_row():
    r = parse_csv("Email,Company,Website\na@gmail.com,B,http://[bad\nc@d.com,D,d.com\n")
    assert [c.email for c in r.candidates] == ["c@d.com"] and r.rejected[0]["row"] == 2


def test_one_huge_field_rejects_only_that_row():
    r = parse_csv("Email,Company\na@b.com," + "x" * 140_000 + "\nc@d.com,D\n")
    assert [c.email for c in r.candidates] == ["c@d.com"] and "too long" in r.rejected[0]["reason"]
