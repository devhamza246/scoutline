"""Title, description and portfolio link in the HTML the server sends.

Streamlit serves the same page for every app: titled "Streamlit", with the content added later by JavaScript. It has no
setting for this, so the image build runs this file once to rewrite the installed page. If a Streamlit upgrade moves the
places edited here, the build fails instead of quietly going back to "Streamlit".
"""
import html
from importlib.util import find_spec
from pathlib import Path

URL = "https://scoutline.hamzacodes.dev/"
PORTFOLIO = "https://hamzacodes.dev"
TITLE = "Scoutline: AI outreach agent with an approval queue"
DESCRIPTION = ("Scoutline researches sales leads and drafts emails with a source for every claim. "
               "You approve each one before it sends. The demo uses fictional companies.")


def rewrite(page: str) -> str:
    head = (f"<title>{html.escape(TITLE)}</title>\n"
            f'    <meta name="description" content="{html.escape(DESCRIPTION)}" />\n'
            f'    <link rel="canonical" href="{URL}" />')  # each visitor gets their own ?w= address
    body = (f"<body>\n    <noscript>\n      <h1>Scoutline</h1>\n      <p>{html.escape(DESCRIPTION)}</p>\n"
            f'      <p>I\'m Hamza Hameed, a Python backend and AI engineer in Lahore, and I built this. '
            f'My other work is at <a href="{PORTFOLIO}">hamzacodes.dev</a>.</p>\n    </noscript>')
    for old, new in (("<title>Streamlit</title>", head), ("<body>", body)):
        if page.count(old) != 1:
            raise ValueError(f"Streamlit's index.html changed: expected one {old}")
        page = page.replace(old, new)
    return page


if __name__ == "__main__":
    index = Path(find_spec("streamlit").origin).parent / "static/index.html"
    index.write_text(rewrite(index.read_text(encoding="utf-8")), encoding="utf-8")
