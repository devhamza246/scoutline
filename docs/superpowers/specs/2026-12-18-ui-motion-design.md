# Scoutline UI motion: design and plan

Intent: make the proofing desk feel alive and explain what the agent is doing, without touching behaviour.
Streamlit only allows CSS/SVG via `ui/style.py`, so all motion is CSS keyframes on `transform` and `opacity`.

## Where motion helps (analysis, per screen/state)
| Screen / state | Problem today | Motion |
|---|---|---|
| Masthead | static page on load | brand needle settles, headline fades up, specimen sheet drops on the desk, highlighter sweeps over the quoted phrase, `f1` footnote stamps in |
| Find leads, researching | a spinner and a text line; no sense of the agent's steps | 3-step stepper (Find companies, Research and draft n of m, Ready for approval) with a moving progress bar and a pulsing active step |
| Tab switch | content pops | 180 ms fade/rise of the panel |
| Approval queue | sheets appear all at once | staggered sheet entrance; slight lift on hover (pointer devices only) |
| Checker chip | no weight | stamps in (clean/warn); blocked chip lands with the red-pen tilt |
| Research brief facts | claims look unverified | rows reveal in sequence, highlighter sweeps each quote, then a tick marks "quote found on page" |
| Approve / error / info alerts | snap in | slide-in with fade (the 0.8 s success before rerun is now readable) |
| Empty queue / log | flat text | same alert entrance |
| Results metrics | static | staggered rise |
| Sidebar ledger | static | rows and ticks cascade in |
| Buttons | colour change only | 1 px press (scale .98), focus unchanged |

## Rules
`prefers-reduced-motion`: all animation and transition off (content simply appears). Only `transform`/`opacity`
animate, no layout shift, nothing wider than the viewport, no widget wrappers re-parented, no new dependency.

## Approaches considered
1. CSS keyframes in `style.py` plus one pure helper (`pipeline_html`) for the stepper. Chosen: matches the stack, zero JS.
2. A JS component (like the tour) for progress. Rejected: iframe, extra weight, harder to keep a11y.
3. `st.status` with default styling. Rejected: no control over look, cannot show the progress bar.

## Plan
1. Tests for `pipeline_stages` / `pipeline_html` (TDD), and a guard test that CSS only animates allowed properties and has a reduced-motion block.
2. Implement CSS + helper, wire the stepper into the polling loop in `ui/app.py`, add tick markup to `facts_html`.
3. Verify with Playwright stills (desktop, 375 px, reduced motion), no horizontal overflow, full test suite.
4. Same change mirrored to scoutline-outreach (identical `ui/`).
