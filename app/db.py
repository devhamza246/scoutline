"""PostgreSQL schema and a tiny query helper. The events table is the CRM activity log: every state change is recorded."""
from __future__ import annotations

import atexit
import json
import os
import threading
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

SCHEMA = """
CREATE TABLE IF NOT EXISTS icps (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    industry    TEXT NOT NULL DEFAULT '',
    min_size    INTEGER,
    max_size    INTEGER,
    titles      TEXT[] NOT NULL DEFAULT '{}',
    offer       TEXT NOT NULL,
    wanted      INTEGER NOT NULL DEFAULT 10,
    status      TEXT NOT NULL DEFAULT 'queued',      -- queued | running | done | failed
    found       INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS leads (
    id             SERIAL PRIMARY KEY,
    icp_id         INTEGER REFERENCES icps(id) ON DELETE SET NULL,
    source         TEXT NOT NULL,
    external_id    TEXT,
    first_name     TEXT NOT NULL DEFAULT '',
    last_name      TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL DEFAULT '',
    email          TEXT NOT NULL,
    email_domain   TEXT NOT NULL,
    company_name   TEXT NOT NULL,
    company_domain TEXT NOT NULL,
    company_size   INTEGER,
    industry       TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'new',      -- new | researching | drafted | failed | skipped
    error          TEXT,
    research_ms    INTEGER,
    draft_ms       INTEGER,
    total_ms       INTEGER,
    cost_usd       NUMERIC(10,5) NOT NULL DEFAULT 0,
    input_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS leads_icp ON leads (icp_id);
CREATE TABLE IF NOT EXISTS briefs (
    id         SERIAL PRIMARY KEY,
    lead_id    INTEGER NOT NULL UNIQUE REFERENCES leads(id) ON DELETE CASCADE,
    facts      JSONB NOT NULL,       -- [{id, statement, source_url, quote}]
    pages      JSONB NOT NULL,       -- {url: text}  the evidence the quotes were verified against
    tool_calls INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS drafts (
    id                  SERIAL PRIMARY KEY,
    lead_id             INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    subject             TEXT NOT NULL,
    body                TEXT NOT NULL,
    claims              JSONB NOT NULL DEFAULT '[]',   -- [{sentence, fact_ids}]
    checks              JSONB NOT NULL DEFAULT '{}',   -- {passed, flags:[{code, severity, message}]}
    status              TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected | sending | sent | dry_run | failed | suppressed
    edited              BOOLEAN NOT NULL DEFAULT FALSE,
    original_subject    TEXT,
    original_body       TEXT,
    reject_reason       TEXT,
    approved_at         TIMESTAMPTZ,
    sent_at             TIMESTAMPTZ,
    provider            TEXT,
    provider_message_id TEXT,
    error               TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS drafts_status ON drafts (status);
CREATE TABLE IF NOT EXISTS events (
    id        BIGSERIAL PRIMARY KEY,
    at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    lead_id   INTEGER,
    draft_id  INTEGER,
    kind      TEXT NOT NULL,
    detail    JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_at ON events (at DESC);
CREATE INDEX IF NOT EXISTS events_kind_at ON events (kind, at);
CREATE TABLE IF NOT EXISTS suppressions (
    id         SERIAL PRIMARY KEY,
    email      TEXT,
    domain     TEXT,
    reason     TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (email IS NOT NULL OR domain IS NOT NULL)
);
-- Each sandbox visitor works in a workspace of their own; outside the sandbox there is only ''. Briefs and drafts belong to their lead.
ALTER TABLE icps ADD COLUMN IF NOT EXISTS workspace TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN IF NOT EXISTS workspace TEXT NOT NULL DEFAULT '';
ALTER TABLE events ADD COLUMN IF NOT EXISTS workspace TEXT NOT NULL DEFAULT '';
ALTER TABLE suppressions ADD COLUMN IF NOT EXISTS workspace TEXT NOT NULL DEFAULT '';
-- Which mailer the approval was given for: an approval from a dry run must not turn into a real email later.
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS approved_for TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS leads_workspace_email_uq ON leads (workspace, lower(email));
CREATE UNIQUE INDEX IF NOT EXISTS suppressions_workspace_email_uq ON suppressions (workspace, lower(email)) WHERE email IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS suppressions_workspace_domain_uq ON suppressions (workspace, lower(domain)) WHERE domain IS NOT NULL;
CREATE INDEX IF NOT EXISTS events_workspace ON events (workspace, id DESC);
DROP INDEX IF EXISTS leads_email_uq;
DROP INDEX IF EXISTS suppressions_email_uq;
DROP INDEX IF EXISTS suppressions_domain_uq;
"""
INIT_LOCK = 7265002  # advisory lock: the API and the worker may start together


# One small pool per database and process: Celery forks its workers, and a connection must never be shared across a fork.
_pools: dict[tuple[int, str], ConnectionPool] = {}
_pools_lock = threading.Lock()
os.register_at_fork(after_in_child=lambda: globals().update(_pools_lock=threading.Lock()))


def _pool(url: str) -> ConnectionPool:
    key = (os.getpid(), url)
    with _pools_lock:
        if key not in _pools:
            _pools[key] = ConnectionPool(url, min_size=1, max_size=10, open=True, kwargs={"row_factory": dict_row},
                                         check=ConnectionPool.check_connection)
        return _pools[key]


@atexit.register
def _close_pools() -> None:
    for (pid, _url), pool in list(_pools.items()):
        if pid == os.getpid():
            pool.close()


class Tx:
    """Queries on one connection. Everything done through it is committed together, or not at all."""

    def __init__(self, conn: psycopg.Connection):
        self.c = conn

    def all(self, sql: str, params: tuple | list | None = None) -> list[dict]:
        return self.c.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | list | None = None) -> dict | None:
        return self.c.execute(sql, params).fetchone()

    def run(self, sql: str, params: tuple | list | None = None) -> int:
        """Returns the number of rows affected."""
        return self.c.execute(sql, params).rowcount

    insert = one  # INSERT ... RETURNING; None if ON CONFLICT DO NOTHING suppressed it

    def event(self, kind: str, lead_id: int | None = None, draft_id: int | None = None, workspace: str | None = None, **detail: Any) -> None:
        """Belongs to the lead's workspace unless one is given."""
        self.run("INSERT INTO events (lead_id, draft_id, kind, detail, workspace) VALUES (%s, %s, %s, %s, "
                 "COALESCE(%s, (SELECT workspace FROM leads WHERE id = %s), ''))", (lead_id, draft_id, kind, j(detail), workspace, lead_id))


class DB:
    """Each method is its own transaction; use `tx()` when several statements belong together. Do not call these methods
    inside a `tx()` block: they use another connection and would not see its uncommitted changes."""

    def __init__(self, url: str):
        self.url = url

    @contextmanager
    def tx(self) -> Iterator[Tx]:
        with _pool(self.url).connection() as c:
            yield Tx(c)

    def init(self) -> None:
        with self.tx() as t:
            t.run("SELECT pg_advisory_xact_lock(%s)", (INIT_LOCK,))
            t.c.execute(SCHEMA)

    def all(self, sql: str, params: tuple | list | None = None) -> list[dict]:
        with self.tx() as t:
            return t.all(sql, params)

    def one(self, sql: str, params: tuple | list | None = None) -> dict | None:
        with self.tx() as t:
            return t.one(sql, params)

    def run(self, sql: str, params: tuple | list | None = None) -> int:
        with self.tx() as t:
            return t.run(sql, params)

    def insert(self, sql: str, params: tuple | list | None = None) -> dict | None:
        with self.tx() as t:
            return t.insert(sql, params)

    def event(self, kind: str, lead_id: int | None = None, draft_id: int | None = None, workspace: str | None = None, **detail: Any) -> None:
        with self.tx() as t:
            t.event(kind, lead_id, draft_id, workspace, **detail)


def j(value: Any) -> Jsonb:
    return Jsonb(json.loads(json.dumps(value, default=str)))
