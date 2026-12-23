import httpx
import pytest

from app import sample_world
from app.config import Settings
from app.sources import ApolloSource, ICP, SampleSource, business_email_problem
from app.web import FetchError, SampleWeb, check_url, html_to_page, normalize


# --- SSRF guard --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://10.0.0.5/admin", "http://192.168.1.1/", "http://172.16.0.1/",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://0.0.0.0/", "http://2130706433/",
    "file:///etc/passwd", "ftp://example.com/x", "gopher://example.com/", "javascript:alert(1)",
    "http://user:pass@example.com/", "https://example.com:8443/", "http://example.com:22/", "",
])
def test_ssrf_guard_blocks_unsafe_urls(url):
    with pytest.raises(FetchError):
        check_url(url)


def test_normalize_unifies_quotes_and_space():
    assert normalize("It’s  a\n“quote” – ok") == "it's a \"quote\" - ok"


def test_html_to_page_extracts_text_title_and_same_site_links():
    page = html_to_page("https://acme.example/a", "<html><head><title>T</title></head><body><script>x()</script><h1>Hi</h1>"
                        "<a href='/about'>a</a><a href='https://evil.example/x'>b</a><a href='/about#top'>c</a></body></html>")
    assert page.title == "T" and "x()" not in page.text and "Hi" in page.text
    assert page.links == ["https://acme.example/about"]


# --- sample web ----------------------------------------------------------------------------------------------------
def test_sample_world_is_entirely_fictional_and_reserved():
    cs = sample_world.companies()
    assert len(cs) == 19 and all(c["domain"].endswith(".example") for c in cs)
    assert all(l["email"].endswith(".example") for l in sample_world.leads()) and len(sample_world.leads()) >= 25


def test_sample_web_serves_pages_and_refuses_the_real_internet():
    web = SampleWeb()
    home = web.fetch("https://harborline.example/")
    assert "Harborline Freight" in home.text and any(l.endswith("/news") for l in home.links)
    assert "second warehouse in Antwerp" in web.fetch("https://harborline.example/news").text
    with pytest.raises(FetchError):
        web.fetch("https://www.google.com/")
    with pytest.raises(FetchError):
        web.fetch("https://harborline.example/missing")
    assert web.news("Harborline Freight")[0].source == "Sample Wire"


# --- sources -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("email,ok", [
    ("jane@acme-corp.com", True), ("jane.doe@sub.acme.co.uk", True), ("jane@gmail.com", False), ("x@outlook.com", False),
    ("x@mailinator.com", False), ("not-an-email", False), ("", False), ("email_not_unlocked@acme.com", False),
])
def test_business_email_only(email, ok):
    assert (business_email_problem(email) is None) is ok


def test_sample_source_filters_by_icp():
    src = SampleSource()
    got = src.find(ICP(industry="logistics", min_size=100, max_size=200, titles=["VP", "Head"]), 20)
    assert got and all(c.industry == "logistics" and 100 <= c.company_size <= 200 for c in got)
    assert all(any(t in c.title for t in ("VP", "Head")) for c in got)
    assert len(src.find(ICP(), 5)) == 5
    assert src.find(ICP(industry="underwater basket weaving"), 5) == []


def test_apollo_source_maps_people_and_skips_locked_or_incomplete_rows():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Api-Key"] == "k" and request.url.path.startswith("/api/v1/")
        if request.url.path.endswith("api_search"):
            return httpx.Response(200, json={"people": [{"id": "1"}, {"id": "2"}, {"id": "3"}]})
        return httpx.Response(200, json={"matches": [
            {"id": "1", "first_name": "Ada", "last_name": "L", "title": "CTO", "email": "ada@acme.com",
             "organization": {"name": "Acme", "primary_domain": "acme.com", "estimated_num_employees": 80, "industry": "software"}},
            {"id": "2", "first_name": "No", "last_name": "Mail", "title": "CEO", "email": None, "organization": {"name": "X", "primary_domain": "x.com"}},
            {"id": "3", "first_name": "No", "last_name": "Org", "title": "CEO", "email": "n@y.com", "organization": {}},
        ]})
    src = ApolloSource(Settings(apollo_key="k"), client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = list(src.find(ICP(titles=["CTO"], min_size=50, max_size=200, industry="software"), 5))
    assert [c.email for c in out] == ["ada@acme.com"] and out[0].company_domain == "acme.com" and out[0].source == "apollo"


def test_apollo_errors_are_explained():
    src = ApolloSource(Settings(apollo_key="k"), client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401))))
    with pytest.raises(RuntimeError, match="rejected"):
        src.find(ICP(), 3)
    with pytest.raises(RuntimeError, match="not set"):
        ApolloSource(Settings(apollo_key="")).find(ICP(), 3)
