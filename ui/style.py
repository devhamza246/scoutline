"""Visual identity for the Streamlit UI: a proofing desk.

Drafts are sheets of paper on a lichen-grey desk. Each claim in a draft is proofed against its source, so quotes get a
highlighter mark and sources read like footnotes. Verdigris means approved or clean, red pen means blocked.
Type: Familjen Grotesk for the interface, Source Serif 4 for anything that is a document (emails, quotes).
"""
from __future__ import annotations

import html
import re
from urllib.parse import urlsplit

import streamlit as st

FONTS = ("https://fonts.googleapis.com/css2?family=Familjen+Grotesk:wght@400..700&"
         "family=Source+Serif+4:opsz,wght@8..60,400..700&display=swap")

CSS = """
@import url('__FONTS__');
:root{
  --desk:#DDE2D8; --sheet:#F7F7F1; --ink:#17211B; --muted:#4A564E; --rule:#AEB8A8; --rule-soft:#C6CEC0;
  --verdigris:#1D6B58; --verdigris-d:#14503F; --pen:#B8321B; --amber:#8A5A00; --mark:#F3E27A;
  --ui:'Familjen Grotesk',system-ui,-apple-system,'Segoe UI',sans-serif;
  --doc:'Source Serif 4',Georgia,'Times New Roman',serif;
}
html,body,.stApp,[data-testid="stAppViewContainer"]{background:var(--desk);color:var(--ink);font-family:var(--ui);}
.stApp *{font-family:var(--ui);}
.stApp [data-testid="stIconMaterial"],.stApp [class*="material-icons"],.stApp [data-testid="stExpanderToggleIcon"]{font-family:"Material Symbols Rounded","Material Icons"!important;}
[data-testid="stHeader"]{background:var(--desk);}
@media (max-width:1024px),(pointer:coarse){html .stApp button[data-testid^="stBaseButton"],html .stApp button[role="tab"],html .stApp button[data-testid="stExpandSidebarButton"],html .stApp button[data-testid="stMainMenuButton"]{min-height:44px;min-width:44px;}}
[data-testid="stToolbar"],[data-testid="stDecoration"],[data-testid="stStatusWidget"]{display:none;}
.block-container{max-width:1120px;padding:2.2rem 2rem 5rem;}
h1,h2,h3,h4{font-family:var(--ui);color:var(--ink);letter-spacing:-.015em;}
h2,h3{font-weight:650;}
[data-testid="stHeading"] h2,[data-testid="stMarkdownContainer"] h2{font-size:1.55rem;line-height:1.15;padding-top:.4rem;}
a,.stApp a{color:var(--verdigris-d);text-underline-offset:3px;text-decoration-thickness:1px;}
.stApp a:hover{color:var(--ink);}
:focus-visible{outline:3px solid var(--ink)!important;outline-offset:2px;}
[data-testid="stCaptionContainer"],.stApp small{color:var(--muted);}

/* masthead */
.mast{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,.85fr);gap:2.5rem;align-items:end;padding:.5rem 0 2rem;border-bottom:2px solid var(--ink);margin-bottom:1.6rem;}
.brand{display:flex;align-items:center;gap:.6rem;font-weight:700;font-size:1.15rem;letter-spacing:-.01em;margin-bottom:1.4rem;}
.brand svg{width:30px;height:30px;flex:none;}
.mast .headline{font-size:clamp(1.6rem,2.7vw,2.25rem);line-height:1.1;font-weight:650;letter-spacing:-.025em;max-width:26ch;color:var(--ink);}
.mast .headline span{display:block;color:var(--muted);margin-top:.3rem;}
.specimen{margin:0;background:var(--sheet);border:1px solid var(--rule);padding:1.1rem 1.3rem 1rem;transform:rotate(1.2deg);box-shadow:4px 4px 0 var(--rule-soft);}
.specimen p{font-family:var(--doc);font-size:1.02rem;line-height:1.55;margin:0 0 .7rem;}
.specimen mark,.fact mark{background:linear-gradient(transparent 12%,var(--mark) 12%,var(--mark) 92%,transparent 92%);color:inherit;padding:0 .12em;}
.specimen sup{font-family:var(--ui);font-weight:700;font-size:.7em;color:var(--pen);padding-left:.1em;}
.specimen figcaption{font-size:.82rem;color:var(--muted);border-top:1px solid var(--rule-soft);padding-top:.5rem;}
.specimen figcaption b{color:var(--pen);font-weight:700;}
@media (max-width:820px){.mast{grid-template-columns:1fr;gap:1.6rem}.specimen{transform:none}.block-container{padding:1.4rem 1rem 4rem}}

/* tabs: index tabs on the desk */
[data-baseweb="tab-list"]{gap:.25rem;border-bottom:1px solid var(--ink);}
[data-baseweb="tab-border"],[data-baseweb="tab-highlight"]{display:none;}
[data-baseweb="tab"]{height:auto;padding:.55rem 1rem;background:transparent;border:1px solid transparent;border-bottom:none;border-radius:3px 3px 0 0;color:var(--muted);font-weight:600;font-size:.98rem;}
[data-baseweb="tab"]:hover{color:var(--ink);background:rgba(247,247,241,.5);}
[data-baseweb="tab"][aria-selected="true"]{background:var(--sheet);color:var(--ink);border-color:var(--ink);margin-bottom:-1px;box-shadow:inset 0 3px 0 var(--verdigris);}
[data-baseweb="tab-panel"]{padding-top:1.4rem;}
@media (max-width:640px){[data-baseweb="tab-list"]{overflow-x:auto}[data-baseweb="tab"]{padding:.5rem .7rem;font-size:.9rem;white-space:nowrap}}

/* sheets: forms, expanders, bordered containers */
[data-testid="stForm"],[data-testid="stExpander"] details,div[class*="st-key-draft-"]{background:var(--sheet);border:1px solid var(--rule);border-radius:3px;box-shadow:none;}
[data-testid="stForm"]{padding:1.4rem 1.5rem;}
[data-testid="stExpander"] details{margin-bottom:1.2rem;}
[data-testid="stExpander"] summary{font-weight:600;padding:.8rem 1rem;}
[data-testid="stExpander"] summary:hover{color:var(--verdigris-d);}

/* approval queue: a stack of sheets, edge colour = checker verdict */
div[class*="st-key-draft-"]{padding:1.5rem 1.6rem 1.3rem;margin:0 0 1.9rem;border-left:6px solid var(--rule);
  box-shadow:3px 3px 0 var(--desk),4px 4px 0 var(--rule),7px 7px 0 var(--desk),8px 8px 0 var(--rule-soft);}
div[class*="st-key-draft-clean-"]{border-left-color:var(--verdigris);}
div[class*="st-key-draft-warn-"]{border-left-color:#C9962B;}
div[class*="st-key-draft-block-"]{border-left-color:var(--pen);}
.lead-head h3{font-size:1.45rem;margin:0;padding:0;line-height:1.15;}
.lead-head p{margin:.3rem 0 1.1rem;color:var(--muted);font-size:.93rem;}
.chip{display:inline-block;font-weight:700;font-size:.82rem;padding:.2rem .65rem;border:1.5px solid currentColor;border-radius:99px;white-space:nowrap;}
.chip-clean{color:var(--verdigris-d)}.chip-warn{color:var(--amber)}.chip-block{color:var(--pen);transform:rotate(-2deg);}
.verdict{display:flex;justify-content:flex-end;align-items:flex-start;}
.facts-title{font-weight:700;font-size:.95rem;margin:0 0 .6rem;padding-bottom:.4rem;border-bottom:1px solid var(--ink);}
.fact{display:grid;grid-template-columns:2.1rem 1fr;gap:.2rem .5rem;margin:0 0 1rem;}
.fact .fid{font-weight:700;font-size:.78rem;color:var(--pen);border:1.5px solid var(--pen);border-radius:50%;width:1.7rem;height:1.7rem;display:grid;place-items:center;margin-top:.1rem;}
.fact .claim{font-weight:600;font-size:.95rem;line-height:1.35;margin:0;}
.fact blockquote,.fact blockquote p{color:var(--ink)!important;}
.fact blockquote p{margin:0;}
.fact blockquote{grid-column:2;margin:0;font-family:var(--doc);font-size:.97rem;line-height:1.5;border-left:2px solid var(--rule);padding-left:.7rem;}
.fact .src{grid-column:2;font-size:.85rem;}

/* fields */
[data-testid="stTextInput"] label p,[data-testid="stTextArea"] label p,[data-testid="stNumberInput"] label p,[data-testid="stSlider"] label p,[data-testid="stFileUploader"] label p,[data-testid="stCheckbox"] label p{font-weight:600;font-size:.9rem;color:var(--ink);}
[data-baseweb="input"],[data-baseweb="base-input"],[data-baseweb="textarea"]{background:#FDFDF9!important;border-radius:2px!important;border:1px solid var(--rule)!important;}
[data-baseweb="input"]:focus-within,[data-baseweb="textarea"]:focus-within{border-color:var(--ink)!important;box-shadow:0 0 0 2px var(--mark)!important;}
[data-testid="stTextInput"] input,[data-testid="stNumberInput"] input{background:transparent!important;}
[data-testid="stTextArea"] textarea{font-family:var(--doc);font-size:1.02rem;line-height:1.6;background:#FDFDF9!important;}
[data-testid="stNumberInput"] button{background:transparent;}
[data-testid="stSlider"] [role="slider"]{background:var(--ink)!important;border-color:var(--ink)!important;}

/* buttons */
.stApp .stButton button,.stApp [data-testid="stFormSubmitButton"] button,.stApp [data-testid="stDownloadButton"] button{border-radius:2px;font-weight:650;font-size:.97rem;padding:.5rem 1.1rem;min-height:2.6rem;transition:background-color .12s,color .12s;}
.stApp button[data-testid="stBaseButton-primary"],.stApp button[data-testid="stBaseButton-primaryFormSubmit"]{background:var(--verdigris);border:1px solid var(--verdigris-d);color:#fff;}
.stApp button[data-testid="stBaseButton-primary"]:hover,.stApp button[data-testid="stBaseButton-primaryFormSubmit"]:hover{background:var(--verdigris-d);color:#fff;}
.stApp button[data-testid="stBaseButton-primary"]:disabled{background:var(--rule-soft);border-color:var(--rule);color:var(--muted);}
.stApp button[data-testid="stBaseButton-secondary"],.stApp button[data-testid="stBaseButton-secondaryFormSubmit"]{background:transparent;border:1px solid var(--ink);color:var(--ink);}
.stApp button[data-testid="stBaseButton-secondary"]:hover{background:var(--ink);color:var(--sheet);}

/* alerts: margin notes */
[data-testid="stAlert"]{border-radius:2px;border:1px solid var(--rule);border-left-width:5px;background:var(--sheet);color:var(--ink);}
[data-testid="stAlert"] p{color:var(--ink);}
[data-testid="stAlertContainer"]{background:var(--sheet)!important;}
[data-testid="stAlert"]:has([data-testid="stAlertContentError"]){border-left-color:var(--pen);}
[data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]){border-left-color:#C9962B;}
[data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]){border-left-color:var(--verdigris);}
[data-testid="stAlert"]:has([data-testid="stAlertContentInfo"]){border-left-color:var(--ink);}

/* results: ledger numerals */
[data-testid="stMetric"]{border-top:2px solid var(--ink);padding-top:.7rem;}
[data-testid="stMetricLabel"] p{font-weight:600;color:var(--muted);font-size:.9rem;}
[data-testid="stMetricValue"]{font-weight:650;font-size:2.6rem;letter-spacing:-.03em;font-variant-numeric:tabular-nums;line-height:1.1;}
[data-testid="stDataFrame"]{border:1px solid var(--rule);border-radius:2px;background:var(--sheet);}
hr{border-color:var(--rule);}

/* sidebar: the rules ledger */
[data-testid="stSidebar"]{background:var(--ink);border-right:none;}
[data-testid="stSidebar"] *{color:#E4E9DE;}
[data-testid="stSidebar"] [data-testid="stSidebarHeader"]{height:1.5rem;}
[data-testid="stSidebar"] button[data-testid="stBaseButton-secondary"]{background:transparent;border:1px solid #8E9C90;color:#E4E9DE;}
[data-testid="stSidebar"] button[data-testid="stBaseButton-secondary"]:hover{background:#E4E9DE;color:var(--ink);}
[data-testid="stSidebar"] [data-testid="stAlert"],[data-testid="stSidebar"] [data-testid="stAlertContainer"]{background:#243229!important;border-color:#3A4A3F;}
[data-testid="stSidebar"] [data-testid="stAlert"]{border-left-color:var(--mark);}
[data-testid="stSidebar"] [data-testid="stAlert"] p{color:#E4E9DE;}
.ledger h4{font-size:1.05rem;margin:1.3rem 0 .6rem;color:#fff;}
.ledger ul{list-style:none;margin:0;padding:0;}
.ledger li{display:grid;grid-template-columns:1.1rem 1fr;gap:.5rem;padding:.5rem 0;border-top:1px solid #3A4A3F;font-size:.93rem;line-height:1.35;}
.ledger li::before{content:"";width:.55rem;height:.3rem;border-left:2px solid var(--mark);border-bottom:2px solid var(--mark);transform:rotate(-45deg);margin-top:.35rem;}

@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important;}}
""".replace("__FONTS__", FONTS)

MARK_SVG = ('<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="13" fill="none" stroke="#17211B" stroke-width="2.5"/>'
            '<path d="M16 3v6M16 23v6M3 16h6M23 16h6" stroke="#17211B" stroke-width="2.5"/>'
            '<path d="M11 21l3-8 8-3-3 8z" fill="#1D6B58"/></svg>')


def inject() -> None:
    st.markdown(f"<style>{CSS}</style>", unsafe_allow_html=True)


def masthead(tagline: tuple[str, str]) -> None:
    st.markdown(
        f'<header class="mast"><div><div class="brand">{MARK_SVG}<span>Scoutline</span></div>'
        f'<div class="headline" role="heading" aria-level="1">{html.escape(tagline[0])}<span>{html.escape(tagline[1])}</span></div></div>'
        '<figure class="specimen"><p>I saw that CargoLeaf launched a supplier emissions portal in October 2026<sup>f1</sup>, '
        'so I wanted to ask about <mark>how your carriers share that data today</mark>.</p>'
        '<figcaption>Every claim links to the page it came from. A claim with no source is <b>blocked</b>.</figcaption></figure></header>',
        unsafe_allow_html=True)


def rules_ledger(items: list[str]) -> None:
    lis = "".join(f"<li>{html.escape(i)}</li>" for i in items)
    st.markdown(f'<div class="ledger"><h4>Rules enforced on every send</h4><ul>{lis}</ul></div>', unsafe_allow_html=True)


def lead_head(name: str, title: str, meta: str) -> str:
    return f'<div class="lead-head"><h3>{html.escape(name)}, {html.escape(title)}</h3><p>{html.escape(meta)}</p></div>'


def verdict(state: str) -> str:
    label = {"clean": "Checker: clean", "warn": "Checker: warnings", "block": "Checker: blocked"}[state]
    return f'<div class="verdict"><span class="chip chip-{state}">{label}</span></div>'


def _norm(s: str) -> str:
    return re.sub(r"\W+", " ", s or "").strip().lower()


def _safe_url(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return url, parts.netloc.removeprefix("www.")


def facts_html(facts: list[dict]) -> str:
    out = ['<p class="facts-title">Research brief: every claim links to its source</p>']
    for f in facts:
        claim, quote = f.get("statement", ""), f.get("quote", "")
        same = _norm(claim) == _norm(quote)
        body = f'<p class="claim">{html.escape(claim)}</p>' if not same else ""
        q = f"<blockquote><mark>{html.escape(quote)}</mark></blockquote>" if quote else ""
        link = _safe_url(f.get("source_url", ""))
        src = (f'<span class="src"><a href="{html.escape(link[0], quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(link[1])}</a></span>'
               if link else "")
        out.append(f'<div class="fact"><span class="fid">{html.escape(str(f.get("id", "")))}</span>{f"<div>{body}</div>" if body else ""}{q}{src}</div>')
    return "".join(out)
