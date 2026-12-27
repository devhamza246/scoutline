"""What a search engine gets from the server, before any JavaScript runs, and the link to the portfolio on the page."""
import re
import sys
from pathlib import Path

import pytest
import streamlit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ui"))
import page_head  # noqa: E402
import style  # noqa: E402

SHIPPED = (Path(streamlit.__file__).parent / "static/index.html").read_text(encoding="utf-8")
PORTFOLIO = 'href="https://hamzacodes.dev"'


def test_served_page_has_its_own_title_and_description():
    page = page_head.rewrite(SHIPPED)
    title = re.findall(r"<title>(.*?)</title>", page)
    description = re.findall(r'<meta name="description" content="(.*?)"', page)
    assert len(title) == len(description) == 1
    assert title[0].startswith("Scoutline: ") and len(title[0]) <= 60  # Google cuts longer ones
    assert "approve" in description[0] and len(description[0]) <= 160


def test_served_page_links_to_the_portfolio_without_javascript():
    body = page_head.rewrite(SHIPPED).split("<body>")[1]
    assert PORTFOLIO in body.split("</noscript>")[0]


def test_visitor_addresses_count_as_one_page():
    assert '<link rel="canonical" href="https://scoutline.hamzacodes.dev/" />' in page_head.rewrite(SHIPPED)


def test_nginx_still_finds_the_places_it_edits():
    page = page_head.rewrite(SHIPPED)  # homelab's streamlit-boot.inc looks for these two
    assert page.count("</title>") == 1 and page.count('<div id="root"></div>') == 1


def test_a_changed_streamlit_page_stops_the_build():
    with pytest.raises(ValueError):
        page_head.rewrite(SHIPPED.replace("<title>Streamlit</title>", "<title>Other</title>"))


def test_image_build_rewrites_the_installed_page_before_dropping_root():
    docker = (ROOT / "Dockerfile").read_text()
    assert docker.index("pip install") < docker.index("python ui/page_head.py") < docker.index("USER scoutline")


def test_browser_tab_keeps_the_served_title():
    assert "page_title=page_head.TITLE" in (ROOT / "ui/app.py").read_text()


def test_masthead_shows_a_portfolio_link(monkeypatch):
    shown = []
    monkeypatch.setattr(style.st, "markdown", lambda text, **kw: shown.append(text))
    style.masthead(("One.", "Two."))
    assert PORTFOLIO in shown[0] and "nofollow" not in shown[0]
