"""Claims and facts are judged against their sources, and the fetcher keeps to the company's own site, robots.txt and checked addresses."""
import json

import httpx
import pytest

from app import web as webmod
from app.agents.checker import check, with_flags
from app.agents.research import ResearchSession, research
from app.agents.verify import check_draft, unsupported
from app.config import Settings
from app.demo_llm import DemoLLM
from app.llm import ScriptedLLM
from app.sources import ApolloSource, ICP
from app.web import FetchError, LiveWeb, Page, SampleWeb
from test_research_checker import FACTS, LEAD, OFFER, QUOTE, clean_email, codes


# --- checker -------------------------------------------------------------------------------------------------------
def body_with(sentence):
    subject, body, claims = clean_email()
    return subject, body.replace("Would a short call", sentence + " Would a short call"), claims


def test_a_tiny_claim_sentence_does_not_vouch_for_the_whole_email():
    subject, body, _ = body_with("Harborline Freight recently doubled its revenue.")
    r = check(subject, body, [{"sentence": "a", "fact_ids": ["f1"]}], FACTS, LEAD, OFFER)
    assert "unsourced_claim" in codes(r)


def test_a_sourced_clause_does_not_cover_an_invented_addition():
    subject, body, claims = clean_email()
    s = claims[0]["sentence"]
    r = check(subject, body.replace(s, s.rstrip(".") + " and doubled its revenue across all of Belgium."), claims, FACTS, LEAD, OFFER)
    assert "unsourced_claim" in codes(r)


@pytest.mark.parametrize("sentence", [
    "Would a call help Harborline Freight?", "Are you open to a quick chat?", "I can show you in a 15-minute call.", "I won't follow up again.",
    "I'm open to any day that suits you."])
def test_ordinary_wording_is_not_mistaken_for_a_claim(sentence):
    subject, body, claims = body_with(sentence)
    assert check(subject, body, claims, FACTS, LEAD, OFFER)["passed"]


def test_a_question_can_still_smuggle_in_a_claim():
    subject, body, claims = body_with("Is it true that Harborline Freight acquired a rival?")
    assert "unsourced_claim" in codes(check(subject, body, claims, FACTS, LEAD, OFFER))


def test_a_greeting_to_the_company_is_not_a_claim():
    subject, body, claims = clean_email()
    assert check(subject, body.replace("Hi Mara,\n\n", "Hi Mara at Harborline Freight, "), claims, FACTS, LEAD, OFFER)["passed"]


def test_one_spam_phrase_is_counted_once():
    subject, body, claims = body_with("Results are not guaranteed.")
    r = check(subject, body, claims, FACTS, LEAD, OFFER)
    assert r["passed"] and "spam_phrases" in codes(r)


def test_a_number_must_come_from_the_facts_the_claim_cites():
    subject, body, claims = clean_email()
    bad = claims[0]["sentence"].replace("a second warehouse", "3 warehouses")
    r = check(subject, body.replace(claims[0]["sentence"], bad), [{**claims[0], "sentence": bad}, *claims[1:]], FACTS, LEAD, OFFER)
    assert "untraceable_number" in codes(r)


def test_with_flags_recounts():
    r = with_flags({"passed": True, "flags": [], "blocking": 0, "warnings": 0}, [{"code": "x", "severity": "block", "message": "m", "sentence": "s"}])
    assert r["passed"] is False and r["blocking"] == 1 and r["flags"][0]["sentence"] == "s"


# --- verifier --------------------------------------------------------------------------------------------------------
def test_verdicts_fail_closed():
    items = [{"id": "a", "statement": "x", "evidence": "x"}, {"id": "b", "statement": "y", "evidence": "x"}, {"id": "c", "statement": "z", "evidence": "x"}]
    llm = ScriptedLLM(lambda *a: json.dumps({"verdicts": [{"id": "a", "supported": True}, {"id": "b", "supported": "yes"}]}))
    assert set(unsupported(items, llm)) == {"b", "c"}  # only a literal true counts; a missing verdict is a no
    assert unsupported([], llm) == {}


def test_a_claim_its_facts_do_not_support_blocks_the_draft():
    subject, body, claims = clean_email()
    d = {"subject": subject, "body": body, "claims": claims}
    llm = ScriptedLLM(lambda *a: json.dumps({"verdicts": [{"id": "c1", "supported": False, "reason": "wrong city"}, {"id": "c2", "supported": True}]}))
    r = check_draft(d, FACTS, LEAD, OFFER, llm)
    flag = next(f for f in r["flags"] if f["code"] == "unsupported_claim")
    assert not r["passed"] and flag["sentence"] == claims[0]["sentence"] and "wrong city" in flag["message"]
    assert check_draft(d, FACTS, LEAD, OFFER, DemoLLM())["passed"]


def test_demo_verifier_notices_a_different_statement():
    assert "x" in unsupported([{"id": "x", "statement": "Harborline Freight went bankrupt last winter.", "evidence": QUOTE}], DemoLLM())


def test_a_fact_its_quote_does_not_support_is_dropped():
    def handler(role, system, messages, tools):
        if role == "verify":
            return json.dumps({"verdicts": [{"id": "f1", "supported": False}]})
        n = len(messages)
        if n == 1:
            return [{"type": "tool_use", "id": "1", "name": "fetch_page", "input": {"url": "https://harborline.example/news"}}]
        if n == 3:
            return [{"type": "tool_use", "id": "2", "name": "record_fact", "input": {
                "statement": "Harborline Freight closed its Antwerp warehouse in 2026.", "source_url": "https://harborline.example/news", "quote": QUOTE}}]
        return "done"
    brief = research(LEAD, ScriptedLLM(handler), SampleWeb())
    assert brief.facts == [] and any("not supported" in n for n in brief.notes)


# --- fetching --------------------------------------------------------------------------------------------------------
def test_a_page_that_redirects_off_the_company_site_is_not_evidence():
    class Moved(SampleWeb):
        def fetch(self, url):
            return Page(url="https://parked.example/", title="x", text="Buy this domain today for a great price.", links=[])
    s = ResearchSession(Moved(), "harborline.example")
    text, err = s.run_tool("fetch_page", {"url": "https://harborline.example/"})
    assert err and "another site" in text and s.brief.pages == {}


def live(monkeypatch, handler, addresses=("93.184.216.34",)):
    monkeypatch.setattr(webmod.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (ip, 443)) for ip in addresses])
    monkeypatch.setattr(webmod.time, "sleep", lambda s: None)
    return LiveWeb(Settings(), transport=httpx.MockTransport(handler))


def html(text="hello"):
    return httpx.Response(200, html=f"<title>t</title><p>{text}</p>")


def host(req):
    return req.headers["host"]


def test_the_connection_uses_the_address_that_was_checked(monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(404) if req.url.path == "/robots.txt" else html()
    page = live(monkeypatch, handler).fetch("https://acme.com/about")
    assert page.url == "https://acme.com/about" and page.text.endswith("hello")
    assert all(r.url.host == "93.184.216.34" and host(r) == "acme.com" and r.extensions["sni_hostname"] == "acme.com" for r in seen)


def test_the_next_checked_address_is_tried_when_one_does_not_answer(monkeypatch):
    def handler(req):
        if req.url.host == "93.184.216.34":
            raise httpx.ConnectError("down")
        return httpx.Response(404) if req.url.path == "/robots.txt" else html()
    assert live(monkeypatch, handler, ("93.184.216.34", "93.184.216.35")).fetch("https://acme.com/").title == "t"


@pytest.mark.parametrize("robots,ok", [(404, True), (403, True), (500, False), (503, False), (None, False)])
def test_robots_that_cannot_be_read_means_no(monkeypatch, robots, ok):
    def handler(req):
        if req.url.path == "/robots.txt":
            if robots is None:
                raise httpx.ReadTimeout("slow")
            return httpx.Response(robots)
        return html()
    w = live(monkeypatch, handler)
    if ok:
        assert w.fetch("https://acme.com/").title == "t"
    else:
        with pytest.raises(FetchError, match="robots.txt"):
            w.fetch("https://acme.com/")


def test_robots_is_checked_again_after_a_redirect(monkeypatch):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private" if host(req) == "www.acme.com" else "")
        if host(req) == "acme.com":
            return httpx.Response(302, headers={"location": "https://www.acme.com/private/x"})
        return html()
    with pytest.raises(FetchError, match="robots.txt"):
        live(monkeypatch, handler).fetch("https://acme.com/")


def test_a_slow_drip_is_cut_off(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(webmod.time, "monotonic", lambda: clock["t"])

    def drip():
        for _ in range(1000):
            clock["t"] += 1
            yield b"x"

    def handler(req):
        return httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(200, headers={"content-type": "text/html"}, content=drip())
    with pytest.raises(FetchError, match="too long"):
        live(monkeypatch, handler).fetch("https://acme.com/")


# --- Apollo -----------------------------------------------------------------------------------------------------------
def test_apollo_searches_then_unlocks_only_as_many_people_as_are_used():
    unlocked = []

    def handler(req):
        if req.url.path.endswith("/mixed_people/api_search"):
            assert req.method == "POST" and req.url.params.get_list("person_titles[]") == ["CTO"]
            assert req.url.params["organization_num_employees_ranges[]"] == "50,200"
            return httpx.Response(200, json={"people": [{"id": str(n), "has_email": n != 1} for n in range(20)]})
        assert req.url.path.endswith("/people/bulk_match")
        ids = [d["id"] for d in json.loads(req.content)["details"]]
        unlocked.extend(ids)
        return httpx.Response(200, json={"matches": [None if i == "0" else {
            "id": i, "first_name": "A", "last_name": "B", "title": "CTO", "email": f"a{i}@acme{i}.com",
            "organization": {"name": "Acme", "website_url": f"https://www.acme{i}.com/", "estimated_num_employees": 80}} for i in ids]})
    src = ApolloSource(Settings(apollo_key="k"), client=httpx.Client(transport=httpx.MockTransport(handler)))
    found = src.find(ICP(titles=["CTO"], min_size=50, max_size=200, wanted=2), 6)
    assert unlocked == []  # searching is free
    first = next(iter(found))
    assert first.external_id == "2" and first.company_domain == "acme2.com" and unlocked == ["0", "2"]


# --- blind review ------------------------------------------------------------------------------------------------------
def test_judge_uses_the_stronger_model(db, settings, monkeypatch):
    from app import llm as llmmod
    from app.pipeline import create_icp, run_icp_sync
    from app.sources import SampleSource
    from eval.blind_review import judge
    run_icp_sync(db, settings, create_icp(db, ICP(offer=OFFER, wanted=1)), DemoLLM(), SampleWeb(), SampleSource())
    used = []
    monkeypatch.setattr(llmmod.AnthropicLLM, "chat", lambda self, role, *a, **k: (used.append(self.model_for(role)), llmmod.Response(
        [{"type": "text", "text": '{"tone": 5}'}], "m"))[1])
    assert judge(db, settings, 1)[0]["tone"] == 5 and used == ["claude-sonnet-5-5"]
