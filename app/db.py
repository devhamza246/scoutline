"""PostgreSQL schema and a tiny query helper. The events table is the CRM activity log: every state change is recorded."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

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
CREATE UNIQUE INDEX IF NOT EXISTS leads_email_uq ON leads (lower(email));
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
    status              TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected | sending | sent | failed | suppressed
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
CREATE UNIQUE INDEX IF NOT EXISTS suppressions_email_uq ON suppressions (lower(email)) WHERE email IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS suppressions_domain_uq ON suppressions (lower(domain)) WHERE domain IS NOT NULL;
"""


class DB:
    def __init__(self, url: str):
        self.url = url

    @contextmanager
    def conn(self) -> Iterator[psycopg.Connection]:
        with psycopg.connect(self.url, row_factory=dict_row, autocommit=False) as c:
            yield c

    def init(self) -> None:
        with self.conn() as c:
            c.execute(SCHEMA)
            c.commit()

    def all(self, sql: str, params: tuple | list | None = None) -> list[dict]:
        with self.conn() as c:
            return c.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | list | None = None) -> dict | None:
        with self.conn() as c:
            return c.execute(sql, params).fetchone()

    def run(self, sql: str, params: tuple | list | None = None) -> int:
        """Execute and commit; returns the number of rows affected."""
        with self.conn() as c:
            cur = c.execute(sql, params)
            c.commit()
            return cur.rowcount

    def insert(self, sql: str, params: tuple | list | None = None) -> dict | None:
        """Execute an INSERT ... RETURNING and commit; None if a ON CONFLICT DO NOTHING suppressed it."""
        with self.conn() as c:
            row = c.execute(sql, params).fetchone()
            c.commit()
            return row

    def event(self, kind: str, lead_id: int | None = None, draft_id: int | None = None, **detail: Any) -> None:
        self.run("INSERT INTO events (lead_id, draft_id, kind, detail) VALUES (%s, %s, %s, %s)",
                 (lead_id, draft_id, kind, Jsonb(json.loads(json.dumps(detail, default=str)))))


def j(value: Any) -> Jsonb:
    return Jsonb(json.loads(json.dumps(value, default=str)))
