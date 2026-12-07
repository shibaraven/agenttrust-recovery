"""Integration fixtures: a fresh PostgreSQL database per run and a real uvicorn server.

Environment: AGENTTRUST_TEST_PG (superuser DSN *without* database name, default
postgresql://postgres@127.0.0.1:5433). Tests never mock the database.
"""
from __future__ import annotations

import os
import json
import secrets
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import psycopg
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "packages/operation-core"), str(ROOT / "services/agenttrust-api")]

from operation_core.db import migrate  # noqa: E402

PG = os.environ.get("AGENTTRUST_TEST_PG", "postgresql://postgres@127.0.0.1:5433")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def database():
    name = "at_test_" + secrets.token_hex(4)
    with psycopg.connect(f"{PG}/postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    dsn = f"{PG}/{name}"
    migrate(dsn)
    app_dsn = dsn.replace("postgres@", "agenttrust_app@", 1)
    yield {"name": name, "super": dsn, "app": app_dsn}
    evidence = Path(os.environ.get("AGENTTRUST_EVIDENCE_DIR", str(ROOT / "test-results")))
    evidence.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        rows = conn.execute("""SELECT k.tenant_id, k.operation_id, o.state, o.receipt,
                (SELECT count(*) FROM mock_orders m WHERE m.tenant_id=k.tenant_id
                 AND m.operation_id=k.operation_id) AS order_count
                FROM operation_keys k LEFT JOIN operations o USING (tenant_id, operation_id)
                ORDER BY k.tenant_id, k.operation_id""").fetchall()
        (evidence / "backend-final-state.json").write_text(json.dumps(rows, default=str, indent=2), encoding="utf-8")
    with psycopg.connect(f"{PG}/postgres", autocommit=True) as conn:
        conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        if os.environ.get("AGENTTRUST_KEEP_DB") != "1":
            conn.execute(f'DROP DATABASE IF EXISTS "{name}"')


class Server:
    def __init__(self, dsn: str):
        os.environ.update({
            "AGENTTRUST_DSN": dsn, "AGENTTRUST_MIGRATE_DSN": "", "AGENTTRUST_SECURE_COOKIES": "0",
            "AGENTTRUST_FAULTS": "1", "AGENTTRUST_TEST_IDENTITIES": "1", "AGENTTRUST_POOL_MAX": "40",
            "AGENTTRUST_ACTION_ORIGIN": "https://agenttrust.example",
        })
        from agenttrust_api.app import create_app
        self.app = create_app()
        self.port = _free_port()
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning", workers=1)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 15
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.server.should_exit = True
        self.thread.join(5)


@pytest.fixture(scope="session")
def server(database):
    srv = Server(database["app"])
    yield srv
    srv.stop()


class Actor:
    """One authenticated browser session (cookie + CSRF), talking real HTTP."""

    def __init__(self, base: str, tenant: str, subject: str, roles: list[str]):
        self.client = httpx.Client(base_url=base, timeout=60)
        r = self.client.post("/v1/session/test-login", json={"tenant_id": tenant, "subject_id": subject, "roles": roles})
        assert r.status_code == 200, r.text
        self.csrf = r.json()["csrf_token"]
        self.tenant = tenant
        self.subject = subject

    def post(self, path: str, body=None, *, rid: str | None = None, raw: bytes | None = None, csrf: bool = True):
        headers = {"content-type": "application/json"}
        if csrf:
            headers["x-csrf-token"] = self.csrf
        if rid is not None:
            headers["x-runtime-request-id"] = rid
        content = raw if raw is not None else (None if body is None else httpx.Request("POST", "/", json=body).content)
        return self.client.post(path, content=content, headers=headers)

    def get(self, path: str, **params):
        return self.client.get(path, params=params)

    # ---- business helpers (each mirrors one runtime adapter phase)
    def propose(self, op_id: str, item: str = "FILTER-01", qty: int = 2, rid: str | None = None):
        return self.post("/v1/operations", {"operation_id": op_id, "proposal_revision": 1, "action": "create_demo_order",
                                            "arguments": {"item_id": item, "quantity": qty}}, rid=rid or f"prop-{uuid.uuid4()}")

    def approve(self, op_id: str, digest: str, rid: str):
        return self.post(f"/v1/operations/{op_id}/approve", {"proposal_revision": 1, "action_digest": digest,
                                                             "context": {"kind": "browser_runtime", "runtime_request_id": rid}}, rid=rid)

    def commit(self, op_id: str, digest: str, approval_id: str, rid: str):
        return self.post(f"/v1/operations/{op_id}/commit", {"proposal_revision": 1, "action_digest": digest,
                                                            "approval_id": approval_id}, rid=rid)

    def void(self, op_id: str, digest: str, rid: str | None = None):
        return self.post(f"/v1/operations/{op_id}/void", {"proposal_revision": 1, "action_digest": digest,
                                                          "reason": "USER_CANCEL"}, rid=rid or f"void-{uuid.uuid4()}")

    def status(self, op_id: str):
        return self.client.get(f"/v1/operations/{op_id}")

    def proposed_and_approved(self, item: str = "FILTER-01", qty: int = 2):
        op_id = str(uuid.uuid4())
        r = self.propose(op_id, item, qty)
        assert r.status_code == 201, r.text
        digest = r.json()["action_digest"]
        rid = f"run-{uuid.uuid4()}"
        a = self.approve(op_id, digest, rid)
        assert a.status_code == 201, a.text
        return op_id, digest, a.json()["approval_id"], rid


@pytest.fixture()
def actor_factory(server):
    actors: list[Actor] = []

    def make(tenant: str | None = None, subject: str | None = None, roles=("requester", "approver")) -> Actor:
        a = Actor(server.base, tenant or f"test-{secrets.token_hex(4)}", subject or f"user-{secrets.token_hex(3)}", list(roles))
        actors.append(a)
        return a

    yield make
    for a in actors:
        a.client.close()


@pytest.fixture()
def db(database):
    """Superuser connection for fixtures and final-row assertions (never used by the app)."""
    with psycopg.connect(database["super"], autocommit=True) as conn:
        yield conn


def order_count(db, tenant: str, op_id: str) -> int:
    return db.execute("SELECT count(*) FROM mock_orders WHERE tenant_id = %s AND operation_id = %s", (tenant, op_id)).fetchone()[0]


def db_state(db, tenant: str, op_id: str):
    row = db.execute("SELECT state, version, receipt FROM operations WHERE tenant_id = %s AND operation_id = %s",
                     (tenant, op_id)).fetchone()
    return row


def wait_lock_waiters(db, dbname: str, n: int, timeout: float = 10.0) -> None:
    """Barrier: wait until n backends of the app are blocked on a lock (deterministic ordering)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        c = db.execute("""SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'
                          AND usename = 'agenttrust_app'""", (dbname,)).fetchone()[0]
        if c >= n:
            return
        time.sleep(0.01)
    raise AssertionError(f"expected {n} lock waiters")
