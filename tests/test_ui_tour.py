"""The guided tour: the step list is sane, and the script injected into the page keeps its accessibility and motion promises."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ui"))
import tour  # noqa: E402
import tour_steps  # noqa: E402

STEPS = tour_steps.SCOUTLINE_STEPS


def _script(steps=None, nonce=0):
    return tour.build_script("scoutline", steps or STEPS, nonce=nonce, ready=tour_steps.READY_SELECTOR)


def _cfg(script):
    return json.loads(re.search(r"const cfg = (\{.*\});\n", script).group(1))


def test_step_count_is_between_four_and_seven():
    assert 4 <= len(STEPS) <= 7


def test_every_step_has_a_title_and_a_short_body():
    for s in STEPS:
        assert s["title"].strip() and 0 < len(s["body"]) <= 220, s["title"]
    assert len({s["title"] for s in STEPS}) == len(STEPS)


def test_tour_covers_the_main_flow():
    text = " ".join(s["title"] + " " + s["body"] for s in STEPS).lower()
    for word in ("progress", "find", "result", "approv"):
        assert word in text, word


def test_steps_that_may_be_missing_are_marked_optional_not_required():
    """The first step is the centred welcome, and only steps that can be absent (stepper before a search, sidebar on a phone) are optional."""
    assert "sel" not in STEPS[0]
    assert sum(1 for s in STEPS if not s.get("optional")) >= 4


def test_config_round_trips_and_cannot_break_out_of_the_script_tag():
    steps = [{"title": "</script><b>x", "body": "y"}]
    out = _script(steps)
    assert out.count("</script>") == 1 and _cfg(out)["steps"][0]["title"] == "</script><b>x"


def test_seen_flag_is_per_app_and_old_flag_still_counts():
    out = _script()
    assert '"-tour-seen"' in out and '"tour-seen-"' in out and _cfg(out)["id"] == "scoutline"


def test_manual_replay_uses_a_nonce():
    assert _cfg(_script(nonce=3))["nonce"] == 3


def test_script_is_accessible():
    s = _script()
    for needle in ('role="dialog"', 'aria-modal="true"', "aria-labelledby", "aria-live", "Escape", "ArrowRight", "ArrowLeft", '"Tab"',
                   "prefers-reduced-motion", "scrollIntoView"):
        assert needle in s, needle


def test_script_has_no_network_or_dependencies():
    s = _script()
    assert not re.search(r"https?://|import\s|fetch\(|XMLHttpRequest|src=", s)


def test_card_docks_to_the_bottom_on_phones():
    assert "dock" in _script() and "safe-area-inset-bottom" in _script()
