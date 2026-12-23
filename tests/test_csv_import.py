import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.csv_import import CsvError, MAX_ROWS, parse_csv
from app.demo_llm import DemoLLM
from app.pipeline import process_lead
from app.web import SampleWeb

OFFER = "we help logistics teams cut manual dispatch work with an AI scheduling assistant"

BASIC = """First Name,Last Name,Title,Email,Company,Website,Employees,Industry
Mara,Visser,VP Operations,mara.visser@harborline.example,Harborline Freight,https://www.harborline.example/about,"1,180",logistics
Gavin,Moore,VP Operations,gavin.moore@coldchain.example,ColdChain Partners,,130,logistics
"""


# --- parser ---------------------------------------------------------------------------------------------------------
def test_parses_a_typical_export_and_derives_domains():
    r = parse_csv(BASIC)
    assert r.rejected == [] and r.total_rows == 2
    a, b = r.candidates
    assert (a.first_name, a.last_name, a.title, a.company_name) == ("Mara", "Visser", "VP Operations", "Harborline Freight")
    assert a.company_domain == "harborline.example" and a.company_size == 1180 and a.source == "csv"
    assert b.company_domain == "coldchain.example"            # no website: taken from the work email
    assert r.columns["email"] == "Email" and r.columns["company_domain"] == "Website"


@pytest.mark.parametrize("header", [
    "first_name;last_name;job title;work email;organization;domain;headcount;sector",
    "FIRSTNAME\tLASTNAME\tPosition\tEmail Address\tAccount Name\tCompany Website\tNumber of Employees\tVertical",
])
def test_header_aliases_and_delimiters(header):
    sep = ";" if ";" in header else "\t"
    text = header + "\n" + sep.join(["Ada", "Lovelace", "CTO", "ada@analytical.example", "Analytical", "analytical.example", "50", "software"]) + "\n"
    c = parse_csv(text).candidates[0]
    assert (c.first_name, c.title, c.email, c.company_name, c.company_size, c.industry) == ("Ada", "CTO", "ada@analytical.example", "Analytical", 50, "software")


def test_full_name_column_is_split_and_a_bom_is_ignored():
    r = parse_csv("﻿Name,Email,Company\nAda Lovelace,ada@analytical.example,Analytical\n")
    assert (r.candidates[0].first_name, r.candidates[0].last_name) == ("Ada", "Lovelace")


def test_bad_rows_are_reported_with_a_reason_not_dropped_silently():
    text = ("Email,Company,Website\n"
            ",NoMail Inc,nomail.example\n"
            "a@gmail.com,Personal Co,\n"
            "b@fine.example,Fine Co,\n"
            "b@fine.example,Fine Co again,\n"
            "c@fine2.example,Bad Site,not a domain\n")
    r = parse_csv(text)
    reasons = {x["row"]: x["reason"] for x in r.rejected}
    assert reasons[2] == "no email address"
    assert "no company website" in reasons[3]          # a free-mail address names no company
    assert reasons[5] == "duplicate row in this file"
    assert [c.email for c in r.candidates] == ["b@fine.example", "c@fine2.example"]  # the bad website falls back to the work-email domain
    assert r.candidates[1].company_domain == "fine2.example"


@pytest.mark.parametrize("text,fragment", [
    ("", "empty"), ("   \n  ", "empty"),
    ("Name,Company\nAda,X\n", "no email column"),
    ("Email,Phone\na@b.example,123\n", "no company column"),
    ("Email,Company\n", "no data rows"),
    ("x" * 1_100_000, "larger than"),
])
def test_unusable_files_get_a_clear_error(text, fragment):
    with pytest.raises(CsvError, match=fragment):
        parse_csv(text)


def test_row_cap_and_truncation_flag():
    rows = "\n".join(f"u{i}@c{i}.example,Co {i}" for i in range(MAX_ROWS + 25))
    r = parse_csv("Email,Company\n" + rows)
    assert len(r.candidates) == MAX_ROWS and r.truncated and r.total_rows == MAX_ROWS + 25


def test_company_size_parsing():
    r = parse_csv("Email,Company,Employees\na@a.example,A,\"2,500\"\nb@b.example,B,51-200\nc@c.example,C,lots\nd@d.example,D,0\n")
    assert [c.company_size for c in r.candidates] == [2500, 51, None, None]


def test_the_template_file_in_the_repo_parses():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "examples" / "leads-template.csv").read_text(encoding="utf-8")
    r = parse_csv(text)
    assert len(r.candidates) == 2 and not r.rejected and r.candidates[1].company_domain == "northwind-labs.example"


# --- API --------------------------------------------------------------------------------------------------------------
def make_client(db, settings, **over):
    s = Settings(**{**settings.__dict__, "demo_mode": False, "api_token": "tok", **over})

    def enqueue_lead(lead_id):
        process_lead(db, s, lead_id, DemoLLM(), SampleWeb())
    return TestClient(create_app(s, enqueue_icp=lambda i: None, enqueue_lead=enqueue_lead)), s


H = {"X-API-Token": "tok"}


def test_import_creates_leads_researches_them_and_queues_drafts(db, settings):
    client, _ = make_client(db, settings)
    r = client.post("/api/leads/import", json={"name": "my list", "offer": OFFER, "csv": BASIC}, headers=H)
    body = r.json()
    assert r.status_code == 200 and body["imported"] == 2 and body["rejected"] == [] and body["rows_in_file"] == 2
    assert db.one("SELECT status, found FROM icps WHERE id = %s", (body["id"],)) == {"status": "done", "found": 2}
    leads = db.all("SELECT source, status, company_domain FROM leads ORDER BY id")
    assert [(l["source"], l["status"]) for l in leads] == [("csv", "drafted"), ("csv", "drafted")]
    drafts = client.get("/api/drafts", headers=H).json()
    assert len(drafts) == 2 and all(d["checks"]["passed"] and d["facts"] for d in drafts)
    assert {e["kind"] for e in client.get("/api/activity", headers=H).json()} >= {"lead_added", "researched", "drafted"}


def test_import_applies_the_same_compliance_gate(db, settings):
    db.run("INSERT INTO suppressions (domain, reason) VALUES ('coldchain.example', 'customer')")
    client, _ = make_client(db, settings)
    csv = BASIC + "Pat,Doe,CEO,pat@gmail.com,Personal,personal.example,5,x\n"
    body = client.post("/api/leads/import", json={"offer": OFFER, "csv": csv}, headers=H).json()
    assert body["imported"] == 1
    reasons = [x["reason"] for x in body["rejected"]]
    assert any("suppressed" in x for x in reasons) and any("personal mailbox" in x for x in reasons)
    again = client.post("/api/leads/import", json={"offer": OFFER, "csv": BASIC}, headers=H).json()
    assert again["imported"] == 0 and all("duplicate" in x["reason"] or "suppressed" in x["reason"] for x in again["rejected"])


def test_import_respects_the_credit_cap(db, settings):
    client, _ = make_client(db, settings, max_csv_leads=2)
    rows = "\n".join(f"u{i}@harborline.example,Harborline Freight" for i in range(5))
    body = client.post("/api/leads/import", json={"offer": OFFER, "csv": "Email,Company\n" + rows}, headers=H).json()
    assert body["imported"] == 2 and body["not_imported_over_cap"] == 3 and body["cap"] == 2


def test_import_needs_the_token_and_is_off_in_the_sandbox(db, settings):
    client, _ = make_client(db, settings)
    assert client.post("/api/leads/import", json={"offer": OFFER, "csv": BASIC}).status_code == 401
    assert client.post("/api/leads/import", json={"offer": OFFER, "csv": BASIC}, headers={"X-API-Token": "no"}).status_code == 401
    demo = TestClient(create_app(settings, enqueue_icp=lambda i: None, enqueue_lead=lambda i: None))
    r = demo.post("/api/leads/import", json={"offer": OFFER, "csv": BASIC})
    assert r.status_code == 403 and "sandbox" in r.json()["detail"]
    assert demo.get("/api/status").json()["csv_import"] is False
    assert client.get("/api/status").json()["csv_import"] is True


def test_import_errors_are_readable(db, settings):
    client, _ = make_client(db, settings)
    r = client.post("/api/leads/import", json={"offer": OFFER, "csv": "Name,Company\nAda,X\n"}, headers=H)
    assert r.status_code == 422 and "no email column" in r.json()["detail"]
    assert client.post("/api/leads/import", json={"offer": "short", "csv": BASIC}, headers=H).status_code == 422
    assert client.post("/api/leads/import", json={"offer": OFFER, "csv": "x" * 1_000_001}, headers=H).status_code == 422
    assert db.one("SELECT COUNT(*) AS n FROM leads")["n"] == 0
