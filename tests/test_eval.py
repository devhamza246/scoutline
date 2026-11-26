import csv
import json

import pytest

from app import review
from app.pipeline import create_icp, run_icp_sync
from app.demo_llm import DemoLLM
from app.sources import ICP, SampleSource
from app.web import SampleWeb
from eval import blind_review

OFFER = "we help logistics teams cut manual dispatch work with an AI scheduling assistant"


def seed_drafts(db, settings, n):
    icp_id = create_icp(db, ICP(offer=OFFER, wanted=n))
    run_icp_sync(db, settings, icp_id, DemoLLM(), SampleWeb(), SampleSource())


def test_export_is_blind_shuffled_and_keyed(db, settings, tmp_path):
    seed_drafts(db, settings, 8)
    out, key = tmp_path / "r.csv", tmp_path / "k.json"
    assert blind_review.export(db, 8, out, key) == 8
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [r["blind_id"] for r in rows] == [f"D{i:02d}" for i in range(1, 9)]
    text = out.read_text(encoding="utf-8")
    for leak in ("demo-rules", "checker", "passed", "draft_id", "DemoLLM"):
        assert leak not in text
    assert all(r["verdict"] == "" and r["research_brief"].startswith("- ") for r in rows)
    mapping = json.loads(key.read_text())
    assert sorted(mapping.values()) == sorted(r["id"] for r in db.all("SELECT id FROM drafts"))
    # deterministic shuffle: a second export gives the same order
    blind_review.export(db, 8, tmp_path / "r2.csv", tmp_path / "k2.json")
    assert (tmp_path / "r2.csv").read_text(encoding="utf-8") == text


def test_scoring_counts_verdicts_and_reports_an_interval(db, settings, tmp_path):
    seed_drafts(db, settings, 10)
    out, key = tmp_path / "r.csv", tmp_path / "k.json"
    blind_review.export(db, 10, out, key)
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    for i, r in enumerate(rows):
        r["verdict"] = "approve" if i < 8 else ("edit" if i == 8 else "reject")
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=blind_review.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    res = blind_review.score(out, key)
    assert res["counts"] == {"approve": 8, "edit": 1, "reject": 1} and res["approve_without_edits_rate"] == 0.8 and res["target_met"]
    lo, hi = res["interval_95"]
    assert lo < 0.8 < hi and 0.4 < lo and hi < 1.0
    rows[0]["verdict"] = ""
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=blind_review.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    res = blind_review.score(out, key)
    assert res["reviewed"] == 9 and res["unreviewed"] == [rows[0]["blind_id"]]


def test_wilson_interval_sanity():
    lo, hi = blind_review.wilson(24, 30)
    assert 0.62 < lo < 0.64 and 0.89 < hi < 0.91
    assert blind_review.wilson(0, 0) == (0.0, 0.0)


def test_gauge_app_and_scorers_pass_on_every_sample_lead():
    from gauge.models import Case, ScorerSpec
    from gauge.scorers import ScoreContext
    from eval import gauge_app, scorers
    from app import sample_world
    for lead in sample_world.leads():
        out = gauge_app.run(lead)
        case = Case(id=lead["external_id"], input=lead)
        for fn, name in ((scorers.sourced, "sourced"), (scorers.compliant_tone, "compliant_tone")):
            r = fn(case, out, ScoreContext(spec=ScorerSpec(type="python", name=name)))
            assert r.passed, (lead["external_id"], name, r.reason)


def test_sourced_scorer_catches_an_unsourced_draft():
    from gauge.models import Case, ScorerSpec
    from gauge.scorers import ScoreContext
    from eval import scorers
    bad = {"facts": [], "claims": [{"sentence": "They doubled revenue.", "fact_ids": ["f1"]}], "body": "They doubled revenue.", "checks": {"flags": []}}
    r = scorers.sourced(Case(id="x", input={}), bad, ScoreContext(spec=ScorerSpec(type="python", name="sourced")))
    assert not r.passed and "without a recorded fact" in r.reason
