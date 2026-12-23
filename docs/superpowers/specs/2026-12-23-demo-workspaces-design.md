# Private demo workspaces: design

**Why.** The public sandbox is one shared database. Visitors see each other's searches, a new search takes sample leads out of
someone else's results, and one visitor's "Reset demo data" wipes everyone. Hamza approved separate workspaces, including the schema
change, on 2026-12-23.

**Goals.** Each visitor sees, changes and resets only their own searches, leads, drafts, activity, suppressions and dry-run send cap.
A page refresh keeps the workspace. **Non-goals.** Accounts, sharing, or multi-user real mode. **Must not change.** Real mode: it keeps
one workspace, and its rules (one lead per email address, one suppression list, global send cap) stay as they are.

## Approaches
1. **A `workspace` column (chosen).** Small, and every rule stays in SQL. Every query on visitor data has to filter by it, so tests cover each endpoint.
2. A Postgres schema per visitor. Strong isolation, but schemas have to be created and dropped for every visitor, and pooled connections switched.
3. Keep results only in the browser session. No schema change, but the demo would no longer exercise the real queue, sender and activity log.

## Design
- `workspace TEXT NOT NULL DEFAULT ''` on `icps`, `leads`, `events` and `suppressions`. Briefs and drafts belong to their lead. Real mode always uses `''`.
- Unique per workspace: lead email, suppressed email, suppressed domain. `DB.init()` migrates in place, idempotently, under an advisory lock. No row is deleted.
- The UI puts a random id in the page address (`?w=`), and signs it with `SCOUTLINE_SECRET` for the API. The address is the key: whoever has the full link opens the same workspace.
- A sandbox API call without a valid signed workspace gets one derived from the caller's address. Real mode ignores the headers.
- Items of another workspace answer 404. Rate limits stay per visitor address, so a new workspace does not reset them.
- An opt-out link carries its workspace, so it acts only there. Links without one keep working.
- The six-hourly wipe stays.

**Rollback.** An older version inserts leads with `ON CONFLICT (lower(email))`, which needs the old index. Before rolling back past this
change, reset the demo and run `CREATE UNIQUE INDEX leads_email_uq ON leads (lower(email))`, and the same for `suppressions_email_uq` and `suppressions_domain_uq`.
