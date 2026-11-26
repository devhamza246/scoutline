"""Gauge scorers for Scoutline drafts. Each one encodes a success criterion from the brief."""
from gauge.models import ScoreResult

from app.web import normalize


def _r(name: str, ok: bool, reason: str, ctx) -> ScoreResult:
    return ScoreResult(name=name, passed=ok, score=1.0 if ok else 0.0, reason=reason, required=ctx.spec.required)


def sourced(case, output, ctx):
    """Every claim in the draft maps to a recorded fact whose quote really is in its source page, and the checker found no blocker."""
    facts = {f["id"]: f for f in output.get("facts", [])}
    if not output.get("claims"):
        return _r("sourced", False, "the draft makes no sourced claim (not personalised)", ctx)
    for c in output["claims"]:
        if not c["fact_ids"] or any(i not in facts for i in c["fact_ids"]):
            return _r("sourced", False, f"claim without a recorded fact: {c['sentence'][:60]}", ctx)
        if normalize(c["sentence"]) not in normalize(output["body"]):
            return _r("sourced", False, "a claimed sentence is not in the email", ctx)
    blockers = [f["message"] for f in output["checks"]["flags"] if f["severity"] == "block"]
    return _r("sourced", not blockers, "; ".join(blockers) or "every claim traces to a source", ctx)


def compliant_tone(case, output, ctx):
    """No spam phrasing, placeholders, false familiarity; sensible length; a clear question."""
    bad = [f["code"] for f in output["checks"]["flags"] if f["code"] in ("spam_phrases", "placeholder", "false_familiarity", "deceptive_subject", "link_in_body", "too_long", "too_short", "no_cta")]
    return _r("compliant_tone", not bad, ", ".join(bad) or "clean", ctx)
