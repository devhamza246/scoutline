# scoutline
Purpose: Public sandbox of an outreach agent: researches leads, drafts sourced emails, approval queue, dry-run sender.
Stack: Python 3.12, FastAPI, Celery, Postgres, Streamlit UI, gauge for evals, Docker.

## Commands
- Install: `pip install -e ".[ui,dev]" "git+https://github.com/devhamza246/gauge.git"`
- Run: `docker compose --env-file .env up -d --build` (UI :8815, API :8814/docs)
- Test: `docker run -d -e POSTGRES_PASSWORD=testadmin -p 127.0.0.1:55433:5432 postgres:16-alpine` then `pytest -q`
- Lint/format: none configured
- Single test: `pytest tests/<file>.py::<test> -q`; regression gate: `gauge ci -c eval/gauge.yml`

## Conventions
- Live site runs on fictional companies, a rule-based model stand-in and a dry-run mailer. Keep it that way.
- Every claim in a draft must map to a verified fact (quote present in a fetched page).
- scoutline-outreach merges from here; keep shared code generic. Deploy is manual on the server (rebuild).

## Never
- Enable real sending or fetch real companies in this public repo.
- Commit .env, leads or keys.

Superpowers rules from the workspace CLAUDE.md apply here too.
