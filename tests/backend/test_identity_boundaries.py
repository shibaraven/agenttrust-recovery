import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from agenttrust_api.sessions import SessionStore

INTENT = {"x-agenttrust-session": "1"}


def legacy(server, roles=("requester", "approver"), tenant=None, subject=None):
    store = SessionStore(server.app.state.core.pool)
    token, session = store.create(tenant or "sandbox-legacy-" + uuid.uuid4().hex,
                                  subject or "legacy-owner", list(roles))
    return token, session


def client_for(server, token, session):
    c = httpx.Client(base_url=server.base, headers={**INTENT, "x-csrf-token": session["csrf_token"]})
    c.cookies.set("at_session", token)
    return c


def test_authenticated_legacy_owner_enrolls_once_without_changing_identity(server, db):
    token, session = legacy(server)
    with client_for(server, token, session) as c:
        assert c.get("/v1/session").json()["can_create_recovery_code"]
        assert c.post("/v1/session/recovery-code", headers={"x-csrf-token": ""}, json={}).status_code == 403
        assert c.post("/v1/session/recovery-code", json={"tenant_id": "another"}).status_code == 422
        response = c.post("/v1/session/recovery-code", json={})
        assert response.status_code == 200, response.text
        code = response.json()["recovery_code"]
        assert not c.get("/v1/session").json()["can_create_recovery_code"]
        assert c.post("/v1/session/recovery-code", json={}).status_code == 409
        assert db.execute("SELECT count(*) FROM sandbox_identities WHERE tenant_id=%s",
                          (session["tenant_id"],)).fetchone()[0] == 1
        c.cookies.clear()
        restored = c.post("/v1/session/restore", json={"recovery_code": code}).json()
        assert restored["tenant_id"] == session["tenant_id"]
        assert restored["subject_id"] == session["subject_id"]
        assert restored["roles"] == ["approver", "requester"]


@pytest.mark.parametrize("roles", [("viewer",), ("requester",), ("administrator",)])
def test_legacy_enrollment_cannot_elevate_roles(server, roles):
    token, session = legacy(server, roles=roles)
    with client_for(server, token, session) as c:
        assert not c.get("/v1/session").json()["can_create_recovery_code"]
        assert c.post("/v1/session/recovery-code", json={}).status_code == 403


def test_legacy_enrollment_rejects_expired_or_ambiguous_owner(server, db):
    token, session = legacy(server)
    legacy(server, tenant=session["tenant_id"], subject="another-owner")
    with client_for(server, token, session) as c:
        assert c.post("/v1/session/recovery-code", json={}).status_code == 403
        db.execute("UPDATE sessions SET expires_at=clock_timestamp()-interval '1 second' WHERE tenant_id=%s",
                   (session["tenant_id"],))
        assert c.post("/v1/session/recovery-code", json={}).status_code == 401


def test_two_legacy_sessions_enroll_only_one_recovery_credential(server, db):
    t1, s1 = legacy(server)
    t2, s2 = legacy(server, tenant=s1["tenant_id"], subject=s1["subject_id"])
    with client_for(server, t1, s1) as a, client_for(server, t2, s2) as b:
        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(lambda c: c.post("/v1/session/recovery-code", json={}).status_code, (a, b)))
    assert sorted(results) == [200, 409]
    assert db.execute("SELECT count(*) FROM sandbox_identities WHERE tenant_id=%s", (s1["tenant_id"],)).fetchone()[0] == 1


def test_identity_precondition_never_selects_or_writes_another_tenant(actor_factory, db):
    a, b = actor_factory(), actor_factory()
    response = b.client.get("/v1/operations", headers={"x-agenttrust-identity": a.tenant + ":" + a.subject})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SESSION_IDENTITY_CHANGED"
    assert response.headers["x-agenttrust-identity"] == b.tenant + ":" + b.subject
    response = b.client.post("/v1/operations", headers={
        "x-agenttrust-identity": a.tenant + ":" + a.subject, "x-csrf-token": b.csrf,
        "x-runtime-request-id": str(uuid.uuid4())}, json={
        "operation_id": str(uuid.uuid4()), "proposal_revision": 1,
        "action": "create_demo_order", "arguments": {"item_id": "FILTER-01", "quantity": 1}})
    assert response.status_code == 409
    assert db.execute("SELECT count(*) FROM operation_keys WHERE tenant_id=%s", (b.tenant,)).fetchone()[0] == 0
