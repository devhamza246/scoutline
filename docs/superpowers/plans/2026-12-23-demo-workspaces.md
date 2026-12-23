# Private demo workspaces: plan

**Goal:** every sandbox visitor works in a private workspace. **Spec:** `docs/superpowers/specs/2026-12-23-demo-workspaces-design.md`
**Constraints:** no new dependency; no row deleted by the migration; real mode behaves as before; tests in `tests/test_workspaces.py`, written first.

- [x] **1. Schema.** `app/db.py`: columns, per-workspace unique indexes, `DB.init()` under an advisory lock, `event(..., workspace=None)` (default: the lead's workspace).
  Test: a database with the old schema and rows is migrated, twice, and keeps its rows.
- [x] **2. Rules.** `create_icp(db, icp, workspace="")`; `is_suppressed(db, email, workspace="")`; `suppress(..., workspace="")`; leads take the search's workspace;
  the daily cap counts per workspace; `read_token(settings, token) -> (email, workspace) | None`.
  Tests: two workspaces can hold the same lead; suppression, opt-out and the cap act in one only.
- [x] **3. API.** `workspace(request) -> str`, applied to every endpoint that reads or changes visitor data; 404 for another workspace's items; reset deletes one workspace.
  Tests: each endpoint from a second workspace; forged signature; real mode ignores the headers.
- [x] **4. UI.** `visitor.workspace()` keeps the id in `?w=`; headers on every call. Tests: same id after a rerun, a malformed id is replaced.
- [x] **5. Docs and browser check** with two browsers.

**Review focus:** old rows survive the migration; two containers starting together; a malformed `?w=`; one visitor using up another's send cap; opt-out links issued before the change.
