"""A21 strict parser/schema, A22 keyset paging, A14 primary unavailable."""
from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from operation_core.strict_json import StrictJsonError, parse_strict
from operation_core.validation import SchemaError, validate


def _propose_body(**over):
    body = {"operation_id": str(uuid.uuid4()), "proposal_revision": 1, "action": "create_demo_order",
            "arguments": {"item_id": "FILTER-01", "quantity": 2}}
    body.update(over)
    return body


PARSER_REJECTS = [
    b'{"operation_id":"a","operation_id":"b"}',                       # duplicate key
    b'{"arguments":{"quantity":1,"quantity":2}}',                       # nested duplicate
    b'{"proposal_revision": NaN}',
    b'{"proposal_revision": Infinity}',
    b'{"proposal_revision": -Infinity}',
    b'{"proposal_revision": 1.0}',
    b'{"proposal_revision": 1e0}',
    b'\xff\xfe{}',                                                      # not UTF-8
    b'{"a":"\\ud800"}',                                                 # lone surrogate
    b'{"a":' * 9 + b'1' + b'}' * 9,                                     # depth > 8
    b'{"a": "' + b'x' * (64 * 1024) + b'"}',                            # > 64 KiB
]


@pytest.mark.parametrize("raw", PARSER_REJECTS)
def test_A21_parser_rejects(raw):
    with pytest.raises(StrictJsonError):
        parse_strict(raw)


SCHEMA_REJECTS = [
    _propose_body(proposal_revision=True),                              # bool is not an integer
    _propose_body(proposal_revision="1"),                               # numeric string
    _propose_body(proposal_revision=2),
    _propose_body(operation_id="not-a-uuid"),                           # format checker is live
    _propose_body(operation_id="0AF361BF-390D-4EF6-95BB-56907E680FE8"),  # upper-case
    _propose_body(operation_id="0af361bf390d4ef695bb56907e680fe8"),     # no hyphens
    _propose_body(extra=1),
    _propose_body(arguments={"item_id": "FILTER-01", "quantity": 2, "price": 1}),
    _propose_body(arguments={"item_id": "FILTER-01", "quantity": True}),
    _propose_body(arguments={"item_id": "FILTER-01", "quantity": "2"}),
    _propose_body(arguments={"item_id": "filter-01", "quantity": 2}),
    _propose_body(arguments={"item_id": "FILTER-01", "quantity": 101}),
    _propose_body(action="create_demo_order "),
]


@pytest.mark.parametrize("body", SCHEMA_REJECTS)
def test_A21_schema_rejects(body):
    with pytest.raises(SchemaError):
        validate("propose-request", body)


def test_A21_uuid_format_checker_is_enabled_in_json_schema():
    # The JSON Schema layer itself (not only the explicit check) refuses an invalid UUID.
    from operation_core.validation import _validator
    errors = list(_validator("commit-request").iter_errors({"proposal_revision": 1, "action_digest": "a" * 64,
                                                            "approval_id": "zzzz"}))
    assert any(e.validator == "format" for e in errors)


def test_A21_http_rejections_have_zero_side_effects(actor_factory, db):
    a = actor_factory()
    before = db.execute("SELECT (SELECT count(*) FROM operation_keys), (SELECT count(*) FROM approvals), "
                        "(SELECT count(*) FROM mock_orders)").fetchone()
    for raw in PARSER_REJECTS[:9]:
        assert a.post("/v1/operations", raw=raw, rid="r").status_code == 400
    for body in SCHEMA_REJECTS:
        r = a.post("/v1/operations", raw=json.dumps(body).encode(), rid="r")
        assert r.status_code == 422, (body, r.text)
    op = str(uuid.uuid4())
    digest = a.propose(op).json()["action_digest"]
    for bad in [b'{"proposal_revision":1,"action_digest":"%s","context":{"kind":"browser_runtime","runtime_request_id":"r"},"proposal_revision":1}' % digest.encode(),
                b'{"proposal_revision":1.0,"action_digest":"%s","context":{"kind":"browser_runtime","runtime_request_id":"r"}}' % digest.encode()]:
        assert a.post(f"/v1/operations/{op}/approve", raw=bad, rid="r").status_code == 400
    after = db.execute("SELECT (SELECT count(*) FROM operation_keys), (SELECT count(*) FROM approvals), "
                       "(SELECT count(*) FROM mock_orders)").fetchone()
    assert after[0] == before[0] + 1 and after[1:] == before[1:]


def test_A22_keyset_paging_with_identical_created_at(actor_factory, db):
    a = actor_factory()
    ops = sorted(str(uuid.uuid4()) for _ in range(7))
    for op in ops:
        assert a.propose(op).status_code == 201
    # Fixture: force identical timestamps for five rows (superuser, triggers bypassed).
    db.execute("SET session_replication_role = replica")
    db.execute("UPDATE operation_keys SET created_at = '2026-12-01T03:10:00.123456Z' WHERE operation_id = ANY(%s)",
               (ops[:5],))
    db.execute("SET session_replication_role = DEFAULT")
    seen, cursor, pages = [], None, 0
    while True:
        params = {"scope": "mine", "limit": "2"}
        if cursor:
            params["cursor"] = cursor
        page = a.get("/v1/operations", **params).json()
        seen += [i["operation_id"] for i in page["items"]]
        cursor = page["next_cursor"]
        pages += 1
        if not cursor:
            break
    assert sorted(seen) == ops and len(seen) == len(set(seen)) == 7
    assert pages == 4
    # Resend does not change the sort key.
    created = db.execute("SELECT created_at FROM operation_keys WHERE operation_id = %s", (ops[0],)).fetchone()
    a.propose(ops[0])
    assert db.execute("SELECT created_at FROM operation_keys WHERE operation_id = %s", (ops[0],)).fetchone() == created
    # A cursor from another identity is refused.
    first = a.get("/v1/operations", scope="mine", limit="2").json()["next_cursor"]
    other = actor_factory(tenant=a.tenant)
    r = other.get("/v1/operations", scope="mine", limit="2", cursor=first)
    assert r.status_code == 422 and r.json()["error"]["code"] == "CURSOR_INVALID"
    tampered = first[:-2] + ("AA" if first[-2:] != "AA" else "BB")
    assert a.get("/v1/operations", scope="mine", cursor=tampered).status_code == 422
    # New operations become visible on refresh.
    new = str(uuid.uuid4())
    a.propose(new)
    assert a.get("/v1/operations", scope="mine", limit="1").json()["items"][0]["operation_id"] == new


def test_A14_primary_unavailable_reports_unknown_never_not_found(actor_factory, db, database):
    a = actor_factory()
    op = str(uuid.uuid4())
    digest = a.propose(op).json()["action_digest"]
    admin_dsn = database["super"].rsplit("/", 1)[0] + "/postgres"
    admin = psycopg.connect(admin_dsn, autocommit=True)
    admin.execute(f'ALTER DATABASE "{database["name"]}" ALLOW_CONNECTIONS false')
    try:
        db.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND usename = 'agenttrust_app'",
                   (database["name"],))
        for _ in range(3):
            r = a.status(op)
            assert r.status_code == 503 and r.json()["observation"] == "UNKNOWN"
            assert "NOT_FOUND" not in r.text
        r = a.void(op, digest)
        assert r.status_code == 503 and "TERMINAL_REJECTED" not in r.text
    finally:
        admin.execute(f'ALTER DATABASE "{database["name"]}" ALLOW_CONNECTIONS true')
        admin.close()
    # Recovers once the primary is back.
    for _ in range(50):
        r = a.status(op)
        if r.status_code == 200:
            break
    assert r.json()["state"] == "PENDING"
