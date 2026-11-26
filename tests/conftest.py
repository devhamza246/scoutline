import os

import psycopg
import pytest

from app.config import Settings
from app.db import DB

ADMIN = os.environ.get("SCOUTLINE_TEST_ADMIN_URL", "postgresql://postgres:testadmin@127.0.0.1:55433/postgres")


@pytest.fixture(scope="session")
def database_url():
    try:
        with psycopg.connect(ADMIN, autocommit=True, connect_timeout=3) as conn:
            conn.execute("DROP DATABASE IF EXISTS scoutline_test WITH (FORCE)")
            conn.execute("CREATE DATABASE scoutline_test")
    except psycopg.OperationalError as exc:
        pytest.skip(f"no test Postgres at SCOUTLINE_TEST_ADMIN_URL: {exc}")
    from urllib.parse import urlsplit, urlunsplit
    p = urlsplit(ADMIN)
    url = urlunsplit((p.scheme, p.netloc, "/scoutline_test", "", ""))
    DB(url).init()
    return url


@pytest.fixture
def settings(database_url):
    return Settings(database_url=database_url, demo_mode=True, secret="test-secret", public_url="https://scoutline.test",
                    daily_send_cap=100, min_send_interval_s=0, max_cost_per_lead_usd=0.10)


@pytest.fixture
def db(database_url):
    d = DB(database_url)
    d.run("TRUNCATE events, drafts, briefs, leads, icps, suppressions RESTART IDENTITY CASCADE")
    return d
