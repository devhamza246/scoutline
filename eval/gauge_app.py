"""App under test for Gauge: research + draft + check one sample lead, with no database and no network.

Run by `gauge ci -c eval/gauge.yml`. It exercises the whole agent path (tool loop, fact verification, drafting, checker) with
the rule-based demo model, so it is free and deterministic. Swap `DemoLLM()` for the real client to evaluate real drafts.
"""
import time

from gauge import record_call

from app.agents.draft import draft
from app.agents.research import research
from app.agents.verify import check_draft
from app.demo_llm import DemoLLM
from app.web import SampleWeb

OFFER = "we help B2B teams reach the right buyers with researched, personalised outreach"
_llm, _web = DemoLLM(), SampleWeb()


def run(lead: dict) -> dict:
    t0 = time.perf_counter()
    brief = research(lead, _llm, _web)
    out = {"facts": brief.facts, "tool_calls": brief.tool_calls, "subject": "", "body": "", "claims": [], "checks": {"passed": False, "flags": []}}
    if len(brief.facts) >= 2:
        d = draft(lead, brief.facts, OFFER, "Alex", _llm)
        out.update(d)
        out["checks"] = check_draft(d, brief.facts, lead, OFFER, _llm)
    record_call(model="demo-rules", prompt=lead["company_name"], output=out.get("body", ""), input_tokens=0, output_tokens=0,
                latency_ms=(time.perf_counter() - t0) * 1000)
    return out
