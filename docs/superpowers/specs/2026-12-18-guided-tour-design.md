# Guided tour (popup walkthrough)

**Why:** first-time visitors should be walked through the real controls without reading a page of text. Same behaviour across Hamza's apps.

**Design (calls made, not asked):**
- Auto-starts on first visit; flag `scoutline-tour-seen` in localStorage is set on finish, Skip or Esc. The old `tour-seen-scoutline` flag also counts, so people who saw the old tour are not nagged.
- Popup card anchored to each target, dimmed backdrop and a yellow spotlight ring (same box-shadow hole). Steps: welcome, tab bar, Find button, agent progress stepper (only when a search has run), Approval queue, Results, sidebar rules (desktop only). Optional steps are skipped when their target is absent or off screen.
- Next/Back/Skip, "n of N", Esc, Left/Right, Tab trapped in the card, polite live region, focus returns to the opener. Target is scrolled into view; at 375px the card docks to the bottom and the target is kept above it.
- Motion: spotlight glides (transform, width, height 220ms), card fades in 180ms; both off under `prefers-reduced-motion`.
- "Take the tour" replays it (nonce). No dependency, no network: plain DOM in the parent page from the existing `components.html` iframe.
- Code: `ui/tour.py` (engine, mirrorable byte-for-byte into scoutline-outreach) and `ui/tour_steps.py` (copy and selectors).

**Approaches considered:** (1) rewrite the existing in-repo tour engine (chosen: already proven to reach `window.parent` and survive Streamlit reruns); (2) a JS tour library (rejected: new dependency); (3) Streamlit native dialogs (rejected: cannot highlight real widgets).

**Verification:** `tests/test_ui_tour.py` (step list, config escaping, a11y and motion markers, no network); browser run with Playwright against Streamlit and a stub API at 1280 and 375: auto-start, 6/5 steps, arrow keys, focus trap, Esc sets flag, no re-show after reload, replay.
