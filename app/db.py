"""PostgreSQL access for Level 2 (connection pool + migrations).

Level 1 behaviour is unchanged: if DATABASE_URL is not set the service runs stateless and
`Database.from_env()` returns None.

Environment: DATABASE_URL (libpq URL or conninfo string), DB_POOL_MIN (1), DB_POOL_MAX (10),
DB_CONNECT_TIMEOUT seconds (30) - how long startup waits for the database before failing.
"""
import os
from contextlib import contextmanager
from typing import Iterator, Optional

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from app.migrations import MIGRATIONS, Migration

# Arbitrary constant: serialises migrations when several replicas start at the same time.
MIGRATION_LOCK_KEY = 7_203_001


class DatabaseUnavailable(RuntimeError):
    pass


class Database:
    def __init__(self, url: str, min_size: int = 1, max_size: int = 10, connect_timeout: float = 30.0):
        self.url = url
        self.connect_timeout = connect_timeout
        self._pool = ConnectionPool(
            url, min_size=min_size, max_size=max_size, open=False,
            kwargs={"row_factory": dict_row}, timeout=10.0,
        )

    @classmethod
    def from_env(cls) -> Optional["Database"]:
        url = os.environ.get("DATABASE_URL")
        if not url:
            return None
        return cls(
            url,
            min_size=int(os.environ.get("DB_POOL_MIN", "1")),
            max_size=int(os.environ.get("DB_POOL_MAX", "10")),
            connect_timeout=float(os.environ.get("DB_CONNECT_TIMEOUT", "30")),
        )

    def open(self) -> None:
        try:
            self._pool.open(wait=True, timeout=self.connect_timeout)
        except PoolTimeout as exc:
            self._pool.close()
            raise DatabaseUnavailable(f"database not reachable within {self.connect_timeout}s") from exc

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        """One transaction: committed on normal exit, rolled back on exception."""
        with self._pool.connection() as conn:
            yield conn

    def ping(self) -> bool:
        try:
            with self._pool.connection(timeout=2.0) as conn:
                conn.execute("SELECT 1")
            return True
        except Exception:
            return False

    def migrate(self, migrations: Optional[list[Migration]] = None) -> list[int]:
        """Apply pending migrations in one transaction under an advisory lock.
        Safe to call from several replicas at once; returns the versions applied by THIS call."""
        migrations = MIGRATIONS if migrations is None else migrations
        applied_now: list[int] = []
        with self.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INT PRIMARY KEY, name TEXT NOT NULL, "
                "applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp())"
            )
            done = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
            for m in sorted(migrations, key=lambda m: m.version):
                if m.version in done:
                    continue
                conn.execute(m.sql)
                conn.execute("INSERT INTO schema_migrations (version, name) VALUES (%s, %s)", (m.version, m.name))
                applied_now.append(m.version)
        return applied_now
