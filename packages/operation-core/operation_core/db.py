"""Connection pool and forward-only migrations."""
from __future__ import annotations

from pathlib import Path

import psycopg
from psycopg_pool import ConnectionPool

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def make_pool(dsn: str, *, min_size: int = 2, max_size: int = 20) -> ConnectionPool:
    # Each connection talks to the primary only; no read replica is ever consulted (§9).
    pool = ConnectionPool(dsn, min_size=min_size, max_size=max_size, open=False, timeout=5,
                          kwargs={"autocommit": False, "application_name": "agenttrust-api"})
    pool.open(wait=True, timeout=10)
    return pool


def migrate(dsn: str) -> list[str]:
    applied: list[str] = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT clock_timestamp())")
        done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name in done:
                continue
            with conn.transaction():
                conn.execute(path.read_text("utf-8"))
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            applied.append(path.name)
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'agenttrust_app'").fetchone():
            conn.execute("GRANT SELECT ON schema_migrations TO agenttrust_app")  # readiness check only
    return applied


def migration_head() -> str:
    return sorted(p.name for p in MIGRATIONS.glob("*.sql"))[-1]
