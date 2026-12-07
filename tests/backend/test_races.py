"""Concurrency acceptance checks with a deterministic lock barrier (not random sleeps).

Barrier: a superuser transaction holds the guard row lock; the test starts request A, waits
until PostgreSQL reports A blocked on the lock, then starts B and waits again, then releases.
PostgreSQL grants the row lock to waiters in queue order, so A is decided before B.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from conftest import order_count, wait_lock_waiters

ROUNDS = int(os.environ.get("AGENTTRUST_RACE_ROUNDS", "100"))


def _hold_key(dsn: str, tenant: str, op: str):
    conn = psycopg.connect(dsn)
    conn.execute("SELECT 1 FROM operation_keys WHERE tenant_id = %s AND operation_id = %s FOR UPDATE", (tenant, op))
    return conn


def _race(a, db, database, first: str) -> tuple[dict, dict, str]:
    op, digest, approval, rid = a.proposed_and_approved()
    holder = _hold_key(database["super"], a.tenant, op)
    results: dict[str, object] = {}
    calls = {
        "commit": lambda: a.commit(op, digest, approval, rid),
        "void": lambda: a.void(op, digest),
    }
    second = "void" if first == "commit" else "commit"
    t1 = threading.Thread(target=lambda: results.__setitem__(first, calls[first]()))
    t1.start()
    wait_lock_waiters(db, database["name"], 1)
    t2 = threading.Thread(target=lambda: results.__setitem__(second, calls[second]()))
    t2.start()
    wait_lock_waiters(db, database["name"], 2)
    holder.rollback()
    holder.close()
    t1.join(30)
    t2.join(30)
    return results["commit"].json(), results["void"].json(), op


@pytest.mark.parametrize("first", ["commit", "void"])
def test_A05_commit_void_race_has_exactly_one_terminal_state(actor_factory, db, database, first):
    a = actor_factory()
    for _ in range(ROUNDS):
        c, v, op = _race(a, db, database, first)
        assert c["state"] == v["state"]  # both observe the same single terminal state
        assert c["receipt"]["receipt_id"] == v["receipt"]["receipt_id"]
        n = order_count(db, a.tenant, op)
        if first == "commit":
            assert c["state"] == "COMMITTED" and n == 1
        else:
            assert c["state"] == "TERMINAL_REJECTED" and n == 0


def test_A05_unordered_race_invariant(actor_factory, db):
    """Free-running race (no barrier): whichever wins, the invariant holds."""
    a = actor_factory()
    seen = set()
    for _ in range(ROUNDS):
        op, digest, approval, rid = a.proposed_and_approved()
        with ThreadPoolExecutor(2) as ex:
            fc = ex.submit(a.commit, op, digest, approval, rid)
            fv = ex.submit(a.void, op, digest)
            c, v = fc.result().json(), fv.result().json()
        assert c["state"] == v["state"]
        seen.add(c["state"])
        assert order_count(db, a.tenant, op) == (1 if c["state"] == "COMMITTED" else 0)
    assert seen <= {"COMMITTED", "TERMINAL_REJECTED"}


def test_A06_twenty_concurrent_commits_same_key(actor_factory, db, database):
    a = actor_factory()
    for _ in range(max(5, ROUNDS // 10)):
        op, digest, approval, rid = a.proposed_and_approved()
        before = db.execute("SELECT expires_at FROM approvals WHERE approval_id = %s", (approval,)).fetchone()
        holder = _hold_key(database["super"], a.tenant, op)
        with ThreadPoolExecutor(20) as ex:
            futures = [ex.submit(a.commit, op, digest, approval, rid) for _ in range(20)]
            wait_lock_waiters(db, database["name"], 20)
            holder.rollback()
            holder.close()
            bodies = [f.result() for f in futures]
        assert all(b.status_code == 200 for b in bodies)
        receipts = {b.json()["receipt"]["receipt_id"] for b in bodies}
        assert len(receipts) == 1
        assert order_count(db, a.tenant, op) == 1
        after = db.execute("SELECT expires_at FROM approvals WHERE approval_id = %s", (approval,)).fetchone()
        assert before == after  # no approval extension


def test_A13_approval_expires_while_waiting_for_lock(actor_factory, db, database):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    # Fixture: shorten this approval to expire 1.5 s from now (superuser, guard trigger bypassed).
    db.execute("SET session_replication_role = replica")
    db.execute("UPDATE approvals SET expires_at = clock_timestamp() + interval '1.5 seconds' WHERE approval_id = %s",
               (approval,))
    db.execute("SET session_replication_role = DEFAULT")
    holder = _hold_key(database["super"], a.tenant, op)
    out = {}
    t = threading.Thread(target=lambda: out.__setitem__("r", a.commit(op, digest, approval, rid)))
    t.start()  # the commit transaction begins while the approval is still valid ...
    wait_lock_waiters(db, database["name"], 1)
    time.sleep(2.0)  # ... and only obtains the lock after expiry
    holder.rollback()
    holder.close()
    t.join(30)
    body = out["r"].json()
    assert body["state"] == "TERMINAL_REJECTED"
    assert body["receipt"]["result"]["reason"] == "APPROVAL_EXPIRED"
    assert order_count(db, a.tenant, op) == 0


def test_A15_crash_inside_commit_transaction_rolls_back_everything(actor_factory, db, database):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    # Hold the runtime invocation row: commit blocks *after* inserting the order and updating
    # the operation, i.e. in the middle of its transaction. Then kill that backend.
    holder = psycopg.connect(database["super"])
    holder.execute("""SELECT 1 FROM runtime_invocations WHERE tenant_id = %s AND runtime_request_id = %s
                      AND runtime_action_name = 'operation_approve_commit' FOR UPDATE""", (a.tenant, rid))
    out = {}
    t = threading.Thread(target=lambda: out.__setitem__("r", a.commit(op, digest, approval, rid)))
    t.start()
    wait_lock_waiters(db, database["name"], 1)
    pid = db.execute("""SELECT pid FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'
                        AND usename = 'agenttrust_app'""", (database["name"],)).fetchone()[0]
    db.execute("SELECT pg_terminate_backend(%s)", (pid,))
    t.join(30)
    holder.rollback()
    holder.close()
    assert out["r"].status_code == 503  # the client can only say UNKNOWN
    assert order_count(db, a.tenant, op) == 0
    assert db.execute("SELECT state FROM operations WHERE operation_id = %s", (op,)).fetchone()[0] == "PENDING"
    # After the crash a query converges; a confirmed re-run of the same invocation commits once.
    r = a.commit(op, digest, approval, rid)
    assert r.json()["state"] == "COMMITTED" and order_count(db, a.tenant, op) == 1
