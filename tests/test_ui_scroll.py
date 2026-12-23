"""Auto-scroll to fresh results: the injected script keeps its promises, and only a finished search triggers it."""
import re
import sys
from pathlib import Path

import httpx
from streamlit.testing.v1 import AppTest

UI = Path(__file__).resolve().parents[1] / "ui"
sys.path.insert(0, str(UI))
import scroll  # noqa: E402

STATUS = {"demo_mode": True, "sources": "sample", "model": "stub", "mailer": "dry-run", "real_sending": False, "sending_blockers": [],
          "csv_import": False, "max_csv_leads": 0,
          "limits": {"daily_send_cap": 5, "min_send_interval_s": 60, "per_company_cooldown_days": 30}}
LEAD = {"first_name": "A", "last_name": "B", "title": "VP", "company_name": "Acme", "company_size": 100, "status": "drafted",
        "total_ms": 1200, "cost_usd": 0.0, "error": None}
ICP = {"id": 1, "status": "done", "found": 1, "lead_counts": {"drafted": 1}, "error": None}
STATS = {"per_lead": {"avg_seconds": 1, "avg_cost_usd": 0}, "review": {"approval_without_edits_rate": None, "reviewed": 0},
         "leads": {}, "drafts": {}, "checker": {}}


def _fake_request(method, url, **kw):
    path = url.split("/api", 1)[1]
    if (kw.get("params") or {}).get("status") == "failed":
        return httpx.Response(200, json=[], request=httpx.Request(method, url))
    data = {"/status": STATUS, "/icps": ICP, "/icps/1": ICP, "/leads": [LEAD], "/drafts": [], "/activity": [], "/stats": STATS}[path.split("?")[0]]
    return httpx.Response(200, json=data, request=httpx.Request(method, url))


def _app(monkeypatch):
    monkeypatch.setattr(httpx, "request", _fake_request)
    return AppTest.from_file(str(UI / "app.py"), default_timeout=30)


def _scrolls(at):
    return [i for i in at.get("iframe") if "sl-result" in str(i.proto)]


def test_plain_rerun_does_not_scroll(monkeypatch):
    at = _app(monkeypatch).run()
    assert not at.exception
    assert not _scrolls(at)


def test_finished_search_scrolls_to_results(monkeypatch):
    at = _app(monkeypatch).run()
    at.button[0].click().run()  # "Find and research leads"
    assert not at.exception
    assert len(_scrolls(at)) == 1
    at.run()  # a later rerun (e.g. switching tabs) must leave the page alone
    assert not _scrolls(at)


def test_script_respects_reduced_motion_and_does_not_steal_focus():
    js = scroll.SCRIPT
    assert "prefers-reduced-motion: reduce" in js
    assert "preventScroll" in js
    assert "innerHeight" in js  # skipped when the result is already on screen
    assert "wheel" in js  # a visitor who scrolls themselves wins
    assert ".st-key-result" in js


def test_result_clears_the_opaque_header_when_scrolled_to():
    import style

    assert re.search(r"\.st-key-result\{[^}]*scroll-margin-top:84px", style.CSS.replace(" ", ""))
