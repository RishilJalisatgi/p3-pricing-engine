"""L2-C1: persistence foundation (pool, migrations, lifespan, health/readiness)."""
import threading

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.db import Database, DatabaseUnavailable
from app.main import app
from app.migrations import MIGRATIONS, Migration

pytestmark = pytest.mark.postgres


def test_connect_and_ping(db):
    with db.connection() as conn:
        assert conn.execute("SELECT 1 AS one").fetchone()["one"] == 1
    assert db.ping() is True


def test_migrate_creates_schema_and_is_idempotent(fresh_db_url):
    d = Database(fresh_db_url, connect_timeout=5)
    d.open()
    try:
        assert d.migrate() == [m.version for m in MIGRATIONS]
        assert d.migrate() == []                       # second call applies nothing
        with d.connection() as conn:
            tables = {r["tablename"] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
            versions = [r["version"] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
        assert {"rule_sets", "active_rule_set", "schema_migrations"} <= tables
        assert versions == [m.version for m in MIGRATIONS]
    finally:
        d.close()


def test_concurrent_migrate_from_two_replicas_is_safe(fresh_db_url):
    """Two connections pools (like two replicas) migrate the same empty DB at the same time."""
    dbs = [Database(fresh_db_url, connect_timeout=5) for _ in range(2)]
    for d in dbs:
        d.open()
    results, errors, barrier = [], [], threading.Barrier(2)

    def run(d):
        try:
            barrier.wait()
            results.append(d.migrate())
        except Exception as exc:     # pragma: no cover - reported by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(d,)) for d in dbs]
    [t.start() for t in threads]
    [t.join() for t in threads]
    [d.close() for d in dbs]
    assert not errors
    applied = sorted(v for r in results for v in r)
    assert applied == [m.version for m in MIGRATIONS]   # each migration applied exactly once overall


def test_failed_migration_rolls_back_completely(fresh_db_url):
    d = Database(fresh_db_url, connect_timeout=5)
    d.open()
    try:
        bad = [Migration(1, "ok", "CREATE TABLE t_ok (id INT)"), Migration(2, "boom", "CREATE TABLE t_bad (")]
        with pytest.raises(psycopg.Error):
            d.migrate(bad)
        with d.connection() as conn:
            tables = {r["tablename"] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
        assert "t_ok" not in tables and "schema_migrations" not in tables     # all-or-nothing
        assert d.migrate() == [m.version for m in MIGRATIONS]                 # still recoverable
    finally:
        d.close()


def test_active_rule_set_is_a_singleton_and_references_a_version(db):
    with db.connection() as conn:
        conn.execute("INSERT INTO rule_sets (version, rules, checksum) VALUES (1, '[]', 'x')")
        conn.execute("INSERT INTO active_rule_set (id, version) VALUES (1, 1)")
    with pytest.raises(psycopg.errors.CheckViolation):
        with db.connection() as conn:
            conn.execute("INSERT INTO active_rule_set (id, version) VALUES (2, 1)")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with db.connection() as conn:
            conn.execute("UPDATE active_rule_set SET version = 99 WHERE id = 1")


def test_pool_transaction_commits_and_rolls_back(db):
    with db.connection() as conn:
        conn.execute("INSERT INTO rule_sets (version, rules, checksum) VALUES (1, '[]', 'a')")
    with pytest.raises(RuntimeError):
        with db.connection() as conn:
            conn.execute("INSERT INTO rule_sets (version, rules, checksum) VALUES (2, '[]', 'b')")
            raise RuntimeError("abort")
    with db.connection() as conn:
        assert [r["version"] for r in conn.execute("SELECT version FROM rule_sets")] == [1]


def test_startup_fails_fast_when_database_unreachable(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody:nopass@127.0.0.1:1/none")
    monkeypatch.setenv("DB_CONNECT_TIMEOUT", "1")
    with pytest.raises(DatabaseUnavailable):
        with TestClient(app):
            pass


def test_app_with_database_reports_health_and_readiness(fresh_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    with TestClient(app) as c:
        h = c.get("/health").json()
        assert h["status"] == "ok" and h["database"] == "up"
        assert c.get("/ready").status_code == 200
        # the app migrated the fresh database on startup
        with app.state.db.connection() as conn:
            assert conn.execute("SELECT count(*) AS n FROM schema_migrations").fetchone()["n"] == len(MIGRATIONS)


def test_readiness_turns_503_when_database_goes_away(fresh_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    with TestClient(app) as c:
        app.state.db.close()                       # simulate losing the database
        assert c.get("/health").json()["database"] == "down" and c.get("/health").status_code == 200
        r = c.get("/ready")
        assert r.status_code == 503 and r.json()["database"] == "down"
        app.state.db = None                        # let the lifespan shutdown skip a second close


def test_stateless_mode_without_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as c:
        assert c.get("/health").json()["database"] == "not_configured"
        assert c.get("/ready").status_code == 200
        assert c.post("/quote", json={"cart": {"priced_at": "2026-11-28T10:00:00Z", "lines": [{"sku": "a", "unit_price": 100}]}}).json()["final_total"] == 100
