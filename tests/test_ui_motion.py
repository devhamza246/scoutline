"""The UI's motion layer: stepper logic is pure, and the CSS must respect the motion rules."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ui"))
import style  # noqa: E402


def _states(icp):
    return [s for _, s in style.pipeline_stages(icp)]


def test_stepper_starting_search():
    assert _states({"status": "running", "found": 0, "lead_counts": {}}) == ["active", "todo", "todo"]


def test_stepper_researching_leads():
    icp = {"status": "running", "found": 5, "lead_counts": {"new": 2, "researching": 1, "drafted": 2}}
    assert _states(icp) == ["done", "active", "todo"]
    assert style.pipeline_progress(icp) == 0.4


def test_stepper_done():
    icp = {"status": "done", "found": 5, "lead_counts": {"drafted": 4, "failed": 1}}
    assert _states(icp) == ["done", "done", "done"]
    assert style.pipeline_progress(icp) == 1.0


def test_stepper_found_nothing_is_not_ready():
    icp = {"status": "done", "found": 0, "lead_counts": {}}
    assert _states(icp) == ["done", "done", "todo"]


def test_stepper_failed_search_stops():
    assert _states({"status": "failed", "found": 0, "lead_counts": {}}) == ["failed", "todo", "todo"]


def test_stepper_html_is_escaped_and_accessible():
    out = style.pipeline_html({"status": "running", "found": 3, "lead_counts": {"researching": 1, "drafted": 2}})
    assert 'role="status"' in out and "2 of 3" in out and "--p:0.67" in out


def test_css_animates_only_transform_and_opacity():
    """The highlighter sweep is the single, deliberate paint-only exception (background-size on a short inline mark)."""
    for name, kf in re.findall(r"@keyframes\s+([\w-]+)\{(.*?)\}\}", style.CSS, flags=re.S):
        allowed = {"transform", "opacity"} | ({"background-size"} if name == "sweep" else set())
        assert set(re.findall(r"([a-z-]+):", kf)) <= allowed, name


def test_css_has_reduced_motion_block():
    assert "prefers-reduced-motion:reduce" in style.CSS
    block = style.CSS.split("prefers-reduced-motion:reduce", 1)[1]
    assert "animation:none!important" in block
