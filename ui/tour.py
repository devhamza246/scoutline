"""Guided tour for Streamlit apps: a popup card walks a first-time visitor through real widgets, one highlighted at a time.

    from tour import run_tour
    run_tour("scoutline", STEPS, ready='[role="tablist"]')

Step fields: title, body, and optionally `sel` (CSS selector of the target), `text` (pick the first match whose text contains it),
`tab` (click this tab first, so a target on another tab is on screen) and `optional` (skip the step when its target is absent or
off screen, e.g. the sidebar on a phone). A required step with no target is shown centred, so a missing widget never breaks the tour.

It starts by itself on a visitor's first visit (flag `<id>-tour-seen` in localStorage, set on finish, skip or Esc) and again whenever
st.session_state["tour_nonce"] changes (the "Take the tour" button). The popup is plain DOM injected into the parent page: no network,
no dependency. Keyboard: Right/Left, Esc, Tab stays inside the card. Honours prefers-reduced-motion. On phones the card docks to the bottom.
"""
from __future__ import annotations

import json

_JS = r"""
<script>
(function () {
  const cfg = __CFG__;
  let P; try { P = window.parent; P.document.body; } catch (e) { return; }
  const D = P.document;
  const seenKey = cfg.id + "-tour-seen", legacyKey = "tour-seen-" + cfg.id;
  let seen = false; try { seen = !!(P.localStorage.getItem(seenKey) || P.localStorage.getItem(legacyKey)); } catch (e) {}
  const nonceKey = "__tourNonce_" + cfg.id;
  const manual = !!cfg.nonce && P[nonceKey] !== cfg.nonce;
  P[nonceKey] = cfg.nonce;
  if (!manual && (seen || D.getElementById("tour-root"))) return;
  if (P.__tourCleanup) P.__tourCleanup();

  const css = D.createElement("style"); css.id = "tour-css";
  css.textContent = `
  #tour-root{position:fixed;inset:0;z-index:2147483000;font-family:'Familjen Grotesk',system-ui,-apple-system,'Segoe UI',sans-serif}
  #tour-block{position:fixed;inset:0;background:transparent}
  #tour-block.dim{background:rgba(23,33,27,.7)}
  #tour-hole{position:fixed;top:0;left:0;border-radius:4px;pointer-events:none;box-shadow:0 0 0 9999px rgba(23,33,27,.7),0 0 0 3px #F3E27A;
    transition:transform .22s cubic-bezier(.2,.8,.2,1),width .22s cubic-bezier(.2,.8,.2,1),height .22s cubic-bezier(.2,.8,.2,1)}
  #tour-card{position:fixed;width:min(340px,calc(100vw - 24px));box-sizing:border-box;background:#F7F7F1;color:#17211B;border-radius:3px;
    border-left:6px solid #1D6B58;padding:16px 16px 12px;box-shadow:5px 5px 0 #17211B;line-height:1.45;animation:tour-in .18s ease-out both}
  #tour-card.dock{left:12px;right:12px;width:auto;top:auto;bottom:max(12px,env(safe-area-inset-bottom));box-shadow:0 -2px 0 #17211B}
  #tour-card h2{margin:0 0 6px;padding:0;font-size:17px;font-weight:650;line-height:1.25;color:#17211B;letter-spacing:0}
  #tour-card p{margin:0 0 12px;font-size:14px;color:#2E3A32}
  #tour-bar{display:flex;align-items:center;gap:8px}
  #tour-bar .n{flex:1;font-size:12px;color:#4A564E}
  #tour-card button{font:inherit;font-size:14px;border-radius:2px;padding:6px 14px;min-height:40px;min-width:44px;border:1px solid #17211B;background:transparent;
    color:#17211B;font-weight:600;cursor:pointer}
  #tour-card button.p{background:#1D6B58;border-color:#14503F;color:#fff}
  #tour-card button:focus-visible{outline:3px solid #17211B;outline-offset:2px}
  #tour-card button.s{border-color:transparent;color:#4A564E;text-decoration:underline}
  #tour-card [hidden]{display:none}
  #tour-live{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
  @media (pointer:coarse){#tour-card button{min-height:44px}}
  @keyframes tour-in{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
  @media (prefers-reduced-motion:reduce){#tour-hole{transition:none}#tour-card{animation:none}}`;
  D.head.appendChild(css);

  const root = D.createElement("div"); root.id = "tour-root";
  root.innerHTML = '<div id="tour-block"></div><div id="tour-hole"></div>' +
    '<div id="tour-card" role="dialog" aria-modal="true" aria-labelledby="tour-title" aria-describedby="tour-body">' +
    '<h2 id="tour-title"></h2><p id="tour-body"></p><div id="tour-bar"><span class="n"></span>' +
    '<button class="s" type="button">Skip</button><button class="b" type="button">Back</button>' +
    '<button class="p" type="button">Next</button></div></div><div id="tour-live" aria-live="polite" role="status"></div>';
  D.body.appendChild(root);
  const block = root.querySelector("#tour-block"), hole = root.querySelector("#tour-hole"), card = root.querySelector("#tour-card");
  const title = card.querySelector("h2"), para = card.querySelector("p"), num = card.querySelector(".n"), live = root.querySelector("#tour-live");
  const bSkip = card.querySelector(".s"), bBack = card.querySelector(".b"), bNext = card.querySelector(".p");
  const opener = D.activeElement;
  let steps = cfg.steps, i = 0, timer = null, lastKey = "";

  function find(step) {
    if (!step.sel) return null;
    const all = Array.from(D.querySelectorAll(step.sel));
    const want = (step.text || "").toLowerCase();
    return (want ? all.find(e => (e.textContent || "").toLowerCase().includes(want)) : all[0]) || null;
  }
  function onScreen(el) {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.right > 0 && r.left < P.innerWidth;
  }
  function openTab(step) {
    if (!step.tab) return false;
    const t = Array.from(D.querySelectorAll('[role="tab"]')).find(e => (e.textContent || "").toLowerCase().includes(step.tab.toLowerCase()));
    if (!t || t.getAttribute("aria-selected") === "true") return false;
    t.click(); return true;
  }
  function scrollParent(el) {
    for (let n = el.parentElement; n && n !== D.body; n = n.parentElement) {
      const o = P.getComputedStyle(n).overflowY;
      if ((o === "auto" || o === "scroll") && n.scrollHeight > n.clientHeight) return n;
    }
    return D.scrollingElement || D.documentElement;
  }
  function finish() {
    try { P.localStorage.setItem(seenKey, "1"); } catch (e) {}
    cleanup();
    if (opener && opener.focus && D.contains(opener)) try { opener.focus(); } catch (e) {}
  }
  function cleanup() {
    clearInterval(timer); root.remove(); css.remove();
    D.removeEventListener("keydown", onKey, true); P.removeEventListener("resize", place); delete P.__tourCleanup;
  }
  P.__tourCleanup = cleanup;

  function onKey(ev) {
    if (!D.getElementById("tour-root")) return;
    if (ev.key === "Escape") { ev.preventDefault(); finish(); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); go(1); }
    else if (ev.key === "ArrowLeft") { ev.preventDefault(); go(-1); }
    else if (ev.key === "Tab") {
      const btns = Array.from(card.querySelectorAll("button")).filter(b => !b.hidden);
      const first = btns[0], last = btns[btns.length - 1], a = D.activeElement;
      if (!card.contains(a)) { ev.preventDefault(); bNext.focus(); }
      else if (ev.shiftKey && a === first) { ev.preventDefault(); last.focus(); }
      else if (!ev.shiftKey && a === last) { ev.preventDefault(); first.focus(); }
    }
  }

  function place() {
    if (!D.getElementById("tour-root")) return;
    const step = steps[i], el = step.sel && onScreen(find(step)) ? find(step) : null;
    const vw = P.innerWidth, vh = P.innerHeight, dock = vw <= 640;
    card.classList.toggle("dock", dock);
    const cw = card.offsetWidth, ch = card.offsetHeight;
    const key = [vw, vh, i, el ? JSON.stringify(el.getBoundingClientRect()) : "-"].join("|");
    if (key === lastKey) return; lastKey = key;
    block.classList.toggle("dim", !el);
    if (!el) {
      hole.style.display = "none";
      if (!dock) { card.style.top = Math.max(12, (vh - ch) / 2) + "px"; card.style.left = Math.max(12, (vw - cw) / 2) + "px"; }
      return;
    }
    const r = el.getBoundingClientRect(), pad = 6;
    const top = Math.max(4, r.top - pad), left = Math.max(4, r.left - pad);
    hole.style.display = "block";
    hole.style.transform = "translate(" + left + "px," + top + "px)";
    hole.style.width = Math.min(vw - left - 4, r.width + pad * 2) + "px";
    hole.style.height = Math.min(vh - top - 4, r.height + pad * 2) + "px";
    if (dock) return;
    let cy = r.bottom + 14; if (cy + ch > vh - 8) cy = Math.max(8, r.top - ch - 14);
    if (cy < 8 || cy + ch > vh - 8) cy = Math.max(8, vh - ch - 12);
    let cx = Math.min(Math.max(12, r.left), vw - cw - 12);
    if (r.width < vw * 0.4 && r.right + cw + 24 < vw) {  // a narrow target (e.g. the sidebar): put the card beside it
      cx = r.right + 20; cy = Math.min(Math.max(8, r.top + r.height / 2 - ch / 2), vh - ch - 8);
    }
    card.style.top = cy + "px"; card.style.left = cx + "px";
  }

  function show() {
    const step = steps[i], wait = openTab(step) ? 160 : 0;
    title.textContent = step.title; para.textContent = step.body;
    num.textContent = (i + 1) + " of " + steps.length;
    bBack.hidden = i === 0;
    bNext.textContent = i === steps.length - 1 ? "Done" : "Next";
    live.textContent = "Step " + (i + 1) + " of " + steps.length + ": " + step.title + ". " + step.body;
    card.style.animation = "none"; void card.offsetWidth; card.style.animation = "";
    setTimeout(function () {
      const el = step.sel ? find(step) : null;
      if (el && onScreen(el)) {
        el.scrollIntoView({block: "center", behavior: "auto"});
        if (P.innerWidth <= 640) {  // the docked card covers the bottom: keep the target above it
          const room = P.innerHeight - card.offsetHeight - 20, r = el.getBoundingClientRect();
          if (r.bottom > room) scrollParent(el).scrollBy(0, Math.min(r.bottom - room, Math.max(0, r.top - 8)));
        }
      }
      lastKey = ""; place(); bNext.focus({preventScroll: true});
    }, wait);
  }
  function go(d) { const n = i + d; if (n < 0) return; if (n >= steps.length) return finish(); i = n; show(); }
  bSkip.onclick = finish; bBack.onclick = () => go(-1); bNext.onclick = () => go(1);

  function begin() {
    if (!D.getElementById("tour-root")) return;
    steps = cfg.steps.filter(s => !s.optional || onScreen(find(s)));
    D.addEventListener("keydown", onKey, true); P.addEventListener("resize", place);
    timer = setInterval(place, 300);  // Streamlit reflows as it renders: keep the spotlight on its target
    show();
  }
  let waited = 0;
  (function wait() {
    if (!D.getElementById("tour-root")) return;
    if (!cfg.ready || D.querySelector(cfg.ready) || waited > 6000) return setTimeout(begin, 300);
    waited += 150; setTimeout(wait, 150);
  })();
})();
</script>
"""


def build_script(tour_id: str, steps: list[dict], nonce: int = 0, ready: str | None = None) -> str:
    """The HTML (one <script>) that runs the tour in the visitor's browser."""
    cfg = {"id": tour_id, "steps": steps, "nonce": nonce, "ready": ready}
    return _JS.replace("__CFG__", json.dumps(cfg).replace("<", "\\u003c"))


def run_tour(tour_id: str, steps: list[dict], ready: str | None = None) -> None:
    """Inject the tour. Call once per script run, after the widgets it points at have been drawn."""
    import streamlit as st
    import streamlit.components.v1 as components

    components.html(build_script(tour_id, steps, st.session_state.get("tour_nonce", 0), ready), height=0)


def tour_button(label: str = "Take the tour") -> None:
    """A sidebar/page button that restarts the tour."""
    import streamlit as st

    if st.button(label, use_container_width=True, key="tour_btn"):
        st.session_state["tour_nonce"] = st.session_state.get("tour_nonce", 0) + 1
        st.rerun()
