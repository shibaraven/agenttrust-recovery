"""Backend acceptance checks over real HTTP and real PostgreSQL. IDs refer to SPEC v1.1 §11."""
from __future__ import annotations

import uuid

import httpx

from conftest import db_state, order_count


def test_A01_normal_approve_and_commit(actor_factory, db):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved("FILTER-01", 2)
    r = a.commit(op, digest, approval, rid)
    assert r.status_code == 200, r.text
    env = r.json()
    assert env["state"] == "COMMITTED" and env["lookup"] == "FOUND" and env["authority"] == "primary"
    assert env["receipt"]["result"]["total_minor"] == 3000
    assert env["proposal"]["arguments"] == {"item_id": "FILTER-01", "quantity": 2, "unit_price_minor": 1500,
                                            "total_minor": 3000, "currency": "JPY"}
    assert env["receipt"]["action_digest"] == digest == env["action_digest"]
    assert order_count(db, a.tenant, op) == 1
    row = db.execute("SELECT total_minor, item_id, quantity FROM mock_orders WHERE operation_id = %s", (op,)).fetchone()
    assert row == (3000, "FILTER-01", 2)


def test_A02_commit_done_response_lost_then_reload_finds_same_receipt(actor_factory, db):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    assert a.post("/v1/demo/faults", {"scenario_id": "commit_response_lost", "operation_id": op}).status_code == 201
    lost = a.commit(op, digest, approval, rid)
    assert lost.status_code == 502 and lost.content == b""  # client can only observe UNKNOWN
    s = a.status(op).json()
    assert s["state"] == "COMMITTED"
    receipt_id = s["receipt"]["receipt_id"]
    # A later legal replay returns the same receipt, no new order.
    again = a.commit(op, digest, approval, rid)
    assert again.status_code == 200 and again.json()["receipt"]["receipt_id"] == receipt_id
    assert order_count(db, a.tenant, op) == 1


def test_A03_page_closed_before_send_pending_recovered_and_voided(actor_factory, db):
    a = actor_factory()
    op = str(uuid.uuid4())
    assert a.propose(op).status_code == 201
    listed = a.get("/v1/operations", scope="mine").json()["items"]
    assert any(i["operation_id"] == op and i["state"] == "PENDING" for i in listed)
    v = a.void(op, listed[0]["action_digest"])
    assert v.status_code == 200 and v.json()["state"] == "TERMINAL_REJECTED"
    assert v.json()["receipt"]["result"] == {"reason": "USER_CANCEL"}
    assert order_count(db, a.tenant, op) == 0


def test_A04_interrupted_after_approve_converges_without_new_id(actor_factory, db):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    s = a.status(op).json()
    assert s["state"] == "PENDING" and s["approval_status"] == "ACTIVE"
    v = a.void(op, digest)
    assert v.json()["state"] == "TERMINAL_REJECTED"
    assert a.status(op).json()["approval_status"] == "REVOKED"
    late = a.commit(op, digest, approval, rid)
    assert late.status_code == 200 and late.json()["state"] == "TERMINAL_REJECTED"
    assert order_count(db, a.tenant, op) == 0
    assert db.execute("SELECT count(*) FROM operation_keys WHERE tenant_id = %s", (a.tenant,)).fetchone()[0] == 1


def test_A07_swapped_digest_or_revision_is_refused(actor_factory, db):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    bad = "0" * 64
    assert a.commit(op, bad, approval, rid).status_code == 409
    r = a.post(f"/v1/operations/{op}/commit", {"proposal_revision": 2, "action_digest": digest, "approval_id": approval}, rid=rid)
    assert r.status_code == 422
    assert a.void(op, bad).status_code == 409
    # Same ID, different content: 409, original kept.
    assert a.propose(op, "GLOVE-02", 1).status_code == 409
    s = a.status(op).json()
    assert s["state"] == "PENDING" and s["action_digest"] == digest
    assert s["proposal"]["arguments"]["item_id"] == "FILTER-01"
    ok = a.commit(op, digest, approval, rid)
    assert ok.json()["state"] == "COMMITTED"
    receipt = ok.json()["receipt"]
    assert a.commit(op, bad, approval, rid).status_code == 409
    assert a.status(op).json()["receipt"] == receipt


def test_A08_other_tenant_or_other_user_sees_nothing_and_changes_nothing(actor_factory, db):
    owner = actor_factory()
    op = str(uuid.uuid4())
    digest = owner.propose(op).json()["action_digest"]
    stranger = actor_factory()  # other tenant
    colleague = actor_factory(tenant=owner.tenant, roles=("requester",))  # same tenant, not owner, no tenant-wide read
    missing = str(uuid.uuid4())
    for other in (stranger, colleague):
        g = other.status(op)
        assert g.status_code == 404
        # Identical public answer for "not yours" and "does not exist".
        assert g.json() == other.status(missing).json()
        assert other.void(op, digest).status_code == 404
    assert db_state(db, owner.tenant, op)[0] == "PENDING"
    denials = db.execute("""SELECT count(*) FROM audit_events WHERE event = 'access_denied'
                            AND detail->>'attempted_operation_id' = %s""", (op,)).fetchone()[0]
    assert denials >= 4


def test_A11_void_after_commit_returns_original_success(actor_factory, db):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    committed = a.commit(op, digest, approval, rid).json()
    v = a.void(op, digest)
    assert v.status_code == 200
    assert v.json()["state"] == "COMMITTED" and v.json()["receipt"] == committed["receipt"]
    assert order_count(db, a.tenant, op) == 1


def test_A12_late_commit_after_void_gets_original_rejection(actor_factory, db):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    rejected = a.void(op, digest).json()
    late = a.commit(op, digest, approval, rid)
    assert late.status_code == 200 and late.json()["receipt"] == rejected["receipt"]
    assert order_count(db, a.tenant, op) == 0
    ev = [e["event"] for e in a.get(f"/v1/operations/{op}/events").json()["events"]]
    assert "late_commit_blocked" in ev


def test_A09_registered_key_without_operation_row(actor_factory, db):
    a = actor_factory()
    op = str(uuid.uuid4())
    digest = a.propose(op).json()["action_digest"]
    # Controlled defensive fixture: remove the operations row (superuser, triggers bypassed).
    db.execute("SET session_replication_role = replica")
    db.execute("DELETE FROM operations WHERE tenant_id = %s AND operation_id = %s", (a.tenant, op))
    db.execute("SET session_replication_role = DEFAULT")
    s = a.status(op)
    assert s.status_code == 200 and s.json()["lookup"] == "NOT_FOUND" and s.json()["state"] is None
    rid = "run-a09"
    assert a.approve(op, digest, rid).status_code == 503  # no approval on a broken row
    assert a.commit(op, digest, str(uuid.uuid4()), rid).status_code == 503
    v = a.void(op, digest)
    assert v.status_code == 200 and v.json()["state"] == "TERMINAL_REJECTED"
    late = a.commit(op, digest, str(uuid.uuid4()), rid)
    assert late.status_code == 200 and late.json()["state"] == "TERMINAL_REJECTED"
    assert order_count(db, a.tenant, op) == 0


def test_A10_missing_key_void_claims_nothing(actor_factory, db):
    a = actor_factory()
    op = str(uuid.uuid4())
    v = a.void(op, "a" * 64)
    assert v.status_code == 404
    assert db.execute("SELECT count(*) FROM operations WHERE operation_id = %s", (op,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM operation_keys WHERE operation_id = %s", (op,)).fetchone()[0] == 0


def test_A16_order_without_terminal_state_raises_alert_not_rejection(actor_factory, db):
    a = actor_factory()
    op = str(uuid.uuid4())
    digest = a.propose(op).json()["action_digest"]
    db.execute("""INSERT INTO mock_orders (order_id, tenant_id, operation_id, item_id, quantity, unit_price_minor,
                  total_minor, currency) VALUES ('DEMO-FIXTURE-A16', %s, %s, 'FILTER-01', 2, 1500, 3000, 'JPY')""",
               (a.tenant, op))
    v = a.void(op, digest)
    assert v.status_code == 503 and v.json()["error"]["code"] == "OPERATION_INCONSISTENT"
    assert db_state(db, a.tenant, op)[0] == "PENDING"  # no forged TERMINAL_REJECTED
    rid = "run-a16"
    approval = a.approve(op, digest, rid).json()["approval_id"]
    assert a.commit(op, digest, approval, rid).status_code == 503
    assert db.execute("SELECT count(*) FROM audit_events WHERE operation_id = %s AND event = 'consistency_alert'",
                      (op,)).fetchone()[0] >= 2


def test_A17_backend_refuses_write_without_approval_or_with_forged_fields(actor_factory, db):
    a = actor_factory()
    op = str(uuid.uuid4())
    digest = a.propose(op).json()["action_digest"]
    r = a.commit(op, digest, str(uuid.uuid4()), "run-a17")
    assert r.status_code == 409 and r.json()["error"]["code"] == "APPROVAL_REQUIRED"
    forged = a.post(f"/v1/operations/{op}/commit", {"proposal_revision": 1, "action_digest": digest,
                                                    "approval_id": str(uuid.uuid4()), "confirmed": True}, rid="run-a17")
    assert forged.status_code == 422
    t = a.post("/v1/operations", {"operation_id": str(uuid.uuid4()), "proposal_revision": 1, "action": "create_demo_order",
                                  "arguments": {"item_id": "FILTER-01", "quantity": 1}, "tenant_id": "test-other"}, rid="x")
    assert t.status_code == 422
    assert order_count(db, a.tenant, op) == 0


def test_A19_action_origin_and_content_substitution_refused(actor_factory, db):
    a = actor_factory()
    r = a.post("/v1/operations", {"operation_id": str(uuid.uuid4()), "proposal_revision": 1, "action": "ticket_new",
                                  "arguments": {"item_id": "FILTER-01", "quantity": 1}}, rid="x")
    assert r.status_code == 422
    r = a.post("/v1/operations", {"operation_id": str(uuid.uuid4()), "proposal_revision": 1, "action": "create_demo_order",
                                  "arguments": {"item_id": "FILTER-01", "quantity": 1, "unit_price_minor": 1}}, rid="x")
    assert r.status_code == 422
    op = str(uuid.uuid4())
    env = a.propose(op).json()
    assert env["proposal"]["action_origin"] == "https://agenttrust.example"  # server decided
    # approval and receipt stay bound to the canonical proposal
    rid = "run-a19"
    appr = a.approve(op, env["action_digest"], rid).json()
    assert appr["action_digest"] == env["action_digest"]
    done = a.commit(op, env["action_digest"], appr["approval_id"], rid).json()
    assert done["receipt"]["action_digest"] == env["action_digest"]


def test_A20_approve_idempotency_and_expiry(actor_factory, db):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    first = db.execute("SELECT approved_at, expires_at FROM approvals WHERE approval_id = %s", (approval,)).fetchone()
    replay = a.approve(op, digest, rid)
    assert replay.status_code == 200 and replay.json()["approval_id"] == approval
    second = db.execute("SELECT approved_at, expires_at FROM approvals WHERE approval_id = %s", (approval,)).fetchone()
    assert first == second  # not extended
    other_ctx = a.approve(op, digest, "run-other")
    assert other_ctx.status_code == 409 and other_ctx.json()["error"]["code"] == "APPROVAL_CONTEXT_CONFLICT"
    other_actor = actor_factory(tenant=a.tenant, roles=("approver",))
    assert other_actor.approve(op, digest, rid).json()["error"]["code"] == "APPROVAL_CONTEXT_CONFLICT"
    # Expired approval is not renewable.
    op2, digest2, approval2, rid2 = a.proposed_and_approved()
    db.execute("SET session_replication_role = replica")
    db.execute("UPDATE approvals SET approved_at = clock_timestamp() - interval '10 minutes', "
               "expires_at = clock_timestamp() - interval '5 minutes' WHERE approval_id = %s", (approval2,))
    db.execute("SET session_replication_role = DEFAULT")
    e = a.approve(op2, digest2, rid2)
    assert e.status_code == 409 and e.json()["error"]["code"] == "APPROVAL_NOT_RENEWABLE"
    expired_commit = a.commit(op2, digest2, approval2, rid2)
    assert expired_commit.json()["state"] == "TERMINAL_REJECTED"
    assert expired_commit.json()["receipt"]["result"]["reason"] == "APPROVAL_EXPIRED"
    # Terminal approve: 409 with the original envelope.
    a.commit(op, digest, approval, rid)
    t = a.approve(op, digest, rid)
    assert t.status_code == 409 and t.json()["error"]["code"] == "OPERATION_TERMINAL"
    assert t.json()["envelope"]["state"] == "COMMITTED"


def test_A23_runtime_request_id_binding(actor_factory, db):
    a = actor_factory()
    op1 = str(uuid.uuid4())
    op2 = str(uuid.uuid4())
    assert a.propose(op1, rid="prop-same").status_code == 201
    # Same complete invocation key bound to another operation -> 409, nothing stored for op2.
    r = a.propose(op2, rid="prop-same")
    assert r.status_code == 409 and r.json()["error"]["code"] == "RUNTIME_INVOCATION_CONFLICT"
    assert db.execute("SELECT count(*) FROM operation_keys WHERE operation_id = %s", (op2,)).fetchone()[0] == 0
    # A same-ID resend of the same input under a new runtime ID returns the original proposal.
    again = a.propose(op1, rid="prop-resend")
    assert again.status_code == 200
    digest = again.json()["action_digest"]
    rid = "run-a23"
    approval = a.approve(op1, digest, rid).json()["approval_id"]
    assert a.commit(op1, digest, approval, rid).json()["state"] == "COMMITTED"
    # A new runtime invocation for the same operation cannot create a second order.
    new = a.approve(op1, digest, "run-a23-new")
    assert new.status_code == 409 and new.json()["envelope"]["state"] == "COMMITTED"
    assert a.commit(op1, digest, approval, "run-a23-new").status_code == 200
    assert order_count(db, a.tenant, op1) == 1
    # Header and approval context must agree.
    op3, d3, ap3, rid3 = a.proposed_and_approved()
    assert a.commit(op3, d3, ap3, "run-someone-else").status_code == 409
    mismatch = a.post(f"/v1/operations/{op3}/approve", {"proposal_revision": 1, "action_digest": d3,
                      "context": {"kind": "browser_runtime", "runtime_request_id": "a"}}, rid="b")
    assert mismatch.status_code == 409


def test_SH_C01_context_branches(actor_factory):
    a = actor_factory()
    op = str(uuid.uuid4())
    digest = a.propose(op).json()["action_digest"]
    voice = {"kind": "voice_dtmf", "call_id": str(uuid.uuid4()), "proposal_sequence": 1, "connection_epoch": 1,
             "confirmation_event_id": str(uuid.uuid4())}
    r = a.post(f"/v1/operations/{op}/approve", {"proposal_revision": 1, "action_digest": digest, "context": voice}, rid="r1")
    assert r.status_code == 409 and r.json()["error"]["code"] == "CHANNEL_CONTEXT_MISMATCH"
    mixed = {"kind": "browser_runtime", "runtime_request_id": "r1", "call_id": voice["call_id"]}
    assert a.post(f"/v1/operations/{op}/approve", {"proposal_revision": 1, "action_digest": digest, "context": mixed},
                  rid="r1").status_code == 422
    assert a.post(f"/v1/operations/{op}/approve", {"proposal_revision": 1, "action_digest": digest,
                  "context": {"kind": "browser_runtime", "runtime_request_id": "r1"}, "extra": 1}, rid="r1").status_code == 422


def test_SH_C05_status_code_routing(actor_factory, server):
    anon = httpx.Client(base_url=server.base)
    op = str(uuid.uuid4())
    assert anon.get(f"/v1/operations/{op}").status_code == 401
    viewer = actor_factory(roles=("viewer",))
    assert viewer.post("/v1/operations", {"operation_id": op, "proposal_revision": 1, "action": "create_demo_order",
                                          "arguments": {"item_id": "FILTER-01", "quantity": 1}}, rid="x").status_code == 403
    a = actor_factory()
    assert a.post("/v1/operations", raw=b"{bad", rid="x").status_code == 400
    assert a.post("/v1/operations", {"operation_id": "nope"}, rid="x").status_code == 422
    no_csrf = a.post("/v1/operations", {"operation_id": op}, rid="x", csrf=False)
    assert no_csrf.status_code == 403 and no_csrf.json()["error"]["code"] == "CSRF_REJECTED"
    assert a.status(op).status_code == 404
    assert a.get("/v1/operations/NOT-A-UUID").status_code == 422
    anon.close()


def test_SH_C09_like_new_proposal_only_after_terminal_rejection(actor_factory, db):
    """Recovery rule: a new ID is created only after the old one has a rejection receipt (UI rule, backed by data)."""
    a = actor_factory()
    op = str(uuid.uuid4())
    digest = a.propose(op).json()["action_digest"]
    assert a.void(op, digest).json()["state"] == "TERMINAL_REJECTED"
    new = str(uuid.uuid4())
    assert a.propose(new).status_code == 201
    created = db.execute("SELECT created_at FROM operation_keys WHERE operation_id = %s", (op,)).fetchone()
    a.propose(op)  # resend of the old ID does not touch created_at nor reopen it
    assert db.execute("SELECT created_at FROM operation_keys WHERE operation_id = %s", (op,)).fetchone() == created
    assert a.status(op).json()["state"] == "TERMINAL_REJECTED"


def test_responses_are_no_store(actor_factory):
    a = actor_factory()
    r = a.get("/v1/operations", scope="mine")
    assert r.headers["cache-control"] == "no-store"
