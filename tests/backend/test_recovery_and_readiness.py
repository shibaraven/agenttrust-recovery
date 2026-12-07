"""New identity recovery and release compatibility acceptance checks."""
import hashlib
import uuid

import httpx


HEADERS = {"x-agenttrust-session": "1"}


def test_session_renewal_and_manual_restore_keep_the_same_owner(server, db):
    with httpx.Client(base_url=server.base) as client:
        created = client.post("/v1/session/demo", headers=HEADERS)
        assert created.status_code == 200
        original = created.json()
        code = original["recovery_code"]
        op = str(uuid.uuid4())
        write_headers = {"x-csrf-token": original["csrf_token"], "x-runtime-request-id": "recovery-propose"}
        p = client.post("/v1/operations", headers=write_headers, json={
            "operation_id": op, "proposal_revision": 1, "action": "create_demo_order",
            "arguments": {"item_id": "FILTER-01", "quantity": 2},
        })
        assert p.status_code == 201
        db.execute("UPDATE sessions SET expires_at = clock_timestamp() - interval '1 second' WHERE tenant_id = %s",
                   (original["tenant_id"],))
        assert client.get("/v1/session").status_code == 401
        renewed = client.post("/v1/session/resume", headers=HEADERS)
        assert renewed.status_code == 200
        assert renewed.json()["tenant_id"] == original["tenant_id"]
        assert renewed.json()["subject_id"] == original["subject_id"]
        assert "recovery_code" not in renewed.json()
        assert client.get(f"/v1/operations/{op}").json()["state"] == "PENDING"
        client.cookies.clear()
        assert client.post("/v1/session/resume", headers=HEADERS).status_code == 401
        assert client.post("/v1/session/restore", headers=HEADERS,
                           json={"recovery_code": "x" * 43}).status_code == 401
        restored = client.post("/v1/session/restore", headers=HEADERS, json={"recovery_code": code})
        assert restored.status_code == 200
        assert restored.json()["tenant_id"] == original["tenant_id"]
        assert client.get(f"/v1/operations/{op}").json()["operation_id"] == op
        assert code not in client.get(f"/v1/operations/{op}/events").text
        stored = db.execute("SELECT recovery_hash FROM sandbox_identities WHERE tenant_id = %s",
                            (original["tenant_id"],)).fetchone()[0]
        assert stored == hashlib.sha256(code.encode()).hexdigest()
        assert stored != code


def test_session_endpoints_reject_cross_origin_and_identity_injection(server):
    with httpx.Client(base_url=server.base) as client:
        assert client.post("/v1/session/demo").status_code == 403
        assert client.post("/v1/session/demo", headers={**HEADERS, "origin": "https://other.invalid"}).status_code == 403
        assert client.post("/v1/session/restore", headers=HEADERS,
                           json={"recovery_code": "x" * 43, "tenant_id": "sandbox-victim"}).status_code == 422


def test_ready_checks_contract_registry_and_primary(server, db):
    with httpx.Client(base_url=server.base) as client:
        response = client.get("/health/ready")
        assert response.status_code == 200, response.text
        db.execute("UPDATE release_contract SET action_registry = 'incompatible'")
        try:
            assert client.get("/health/ready").status_code == 503
        finally:
            db.execute("UPDATE release_contract SET action_registry = 'agenttrust-actions-1.2.0'")
        db.execute("UPDATE release_contract SET contract_version = 'invalid'")
        try:
            assert client.get("/health/ready").status_code == 503
        finally:
            db.execute("UPDATE release_contract SET contract_version = '1.1'")
        assert client.get("/health/ready").status_code == 200
