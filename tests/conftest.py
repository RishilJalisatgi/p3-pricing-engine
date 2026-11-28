"""Shared fixtures. PostgreSQL tests use a throw-away database per test.

Point TEST_DATABASE_ADMIN_URL at a server where the role may CREATE DATABASE, e.g.
  postgresql://postgres:postgres@127.0.0.1:5432/postgres          (local server)
  postgresql://p3:p3@localhost:5432/postgres                      (docker compose up -d postgres)
If the server is unreachable, tests marked `postgres` are SKIPPED (and reported as skipped).
"""
import os
import uuid

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from app.db import Database

ADMIN_URL = os.environ.get("TEST_DATABASE_ADMIN_URL", "postgresql://postgres:postgres@127.0.0.1:5432/postgres")


def _admin_connect():
    return psycopg.connect(ADMIN_URL, autocommit=True, connect_timeout=2)


@pytest.fixture(scope="session")
def postgres_available() -> bool:
    try:
        with _admin_connect():
            return True
    except Exception:
        return False


@pytest.fixture
def fresh_db_url(postgres_available):
    """conninfo string of a brand-new EMPTY database (dropped after the test)."""
    if not postgres_available:
        pytest.skip("PostgreSQL not reachable (set TEST_DATABASE_ADMIN_URL)")
    name = f"p3_test_{uuid.uuid4().hex[:12]}"
    with _admin_connect() as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        yield make_conninfo(ADMIN_URL, dbname=name)
    finally:
        with _admin_connect() as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def db(fresh_db_url):
    """Open, migrated Database on a fresh database."""
    database = Database(fresh_db_url, min_size=1, max_size=8, connect_timeout=5)
    database.open()
    database.migrate()
    try:
        yield database
    finally:
        database.close()
