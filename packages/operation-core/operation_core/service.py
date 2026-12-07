"""Operation core: propose / approve / commit / void / status / list (SPEC v1.1 §4-§9, App. F).

Every write takes the permanent guard row lock in ``operation_keys`` first (browser lock
policy), then reads operations, approvals and orders, and decides inside one transaction.
No lock is held across a model call or an external network call.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from . import canonical
from .errors import ApiError, not_available, unknown
from .policy import (BROWSER_POLICY, LOCK_POLICIES, POLICIES, POLICIES_BY_ID, ROLE_SCOPES,
                     RUNTIME_ACTION_FOR_PHASE)
from .validation import ApproveRequest, CommitRequest, ProposeRequest, VoidRequest
from .metrics import Metrics

LOCK_TIMEOUT = "5s"
STATEMENT_TIMEOUT = "15s"
FAULT_STALL_MAX_SECONDS = 60.0
SANDBOX_PREFIXES = ("sandbox-", "test-")


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    subject_id: str
    roles: frozenset[str]
    session_id: str = ""

    @property
    def scopes(self) -> frozenset[str]:
        out: set[str] = set()
        for role in self.roles:
            out |= ROLE_SCOPES.get(role, frozenset())
        return frozenset(out)

    def require(self, scope: str) -> None:
        if scope not in self.scopes:
            raise ApiError(403, "SCOPE_REQUIRED", f"This session lacks the {scope} scope.")


@dataclass
class Outcome:
    status: int
    body: dict[str, Any]
    simulate_response_loss: bool = False
    events: list[str] = field(default_factory=list)


def iso(ts: datetime | None) -> str | None:
    if ts is None:
        return None
    return ts.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class OperationCore:
    def __init__(self, pool: ConnectionPool, *, action_origin: str, cursor_secret: bytes):
        self.pool = pool
        self.action_origin = action_origin
        self.cursor_secret = cursor_secret
        self.metrics = Metrics()

    # ------------------------------------------------------------------ plumbing
    @contextmanager
    def tx(self) -> Iterator[psycopg.Cursor]:
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        cur.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                        cur.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
                        cur.execute("SET LOCAL TIME ZONE 'UTC'")
                        yield cur
        except ApiError as err:
            alert = getattr(err, "alert", None)
            if alert is not None:
                self._persist_alert(*alert)
            raise
        except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as exc:
            raise unknown("LOCK_TIMEOUT", "The operation is busy; query it again before retrying.") from exc
        except (psycopg.OperationalError, psycopg.errors.AdminShutdown, PoolTimeout) as exc:
            raise unknown() from exc

    def _persist_alert(self, tenant_id: str, op_id: str, actor: str, phase: str, problem: str) -> None:
        """Consistency alerts survive the rollback of the refused transaction (separate tx)."""
        try:
            with self.pool.connection() as conn:
                with conn.transaction(), conn.cursor() as cur:
                    self._audit(cur, tenant_id, op_id, actor, "consistency_alert", phase=phase, detail={"problem": problem})
        except Exception:  # noqa: BLE001 - best effort; the caller already receives 503
            pass

    @staticmethod
    def _inconsistent(p: "Principal", op_id: str, phase: str, problem: str, message: str) -> ApiError:
        err = ApiError(503, "OPERATION_INCONSISTENT", message)
        err.alert = (p.tenant_id, op_id, p.subject_id, phase, problem)  # type: ignore[attr-defined]
        return err

    @staticmethod
    def _now(cur) -> datetime:
        # clock_timestamp(), not now(): now() is frozen at transaction start (SPEC §8, A13).
        cur.execute("SELECT clock_timestamp() AS t")
        return cur.fetchone()["t"]

    @staticmethod
    def _audit(cur, p_tenant: str, op_id: str | None, actor: str, event: str, *, phase: str | None = None,
               runtime_request_id: str | None = None, detail: dict[str, Any] | None = None) -> None:
        cur.execute(
            """INSERT INTO audit_events (tenant_id, operation_id, actor, event, phase, runtime_request_id, detail)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (p_tenant, op_id, actor, event, phase, runtime_request_id, Jsonb(detail or {})),
        )

    def _lock_key(self, cur, tenant_id: str, operation_id: str):
        # Choose the registered lock policy from the immutable channel stored on the key.
        cur.execute("SELECT channel FROM operation_keys WHERE tenant_id = %s AND operation_id = %s",
                    (tenant_id, operation_id))
        row = cur.fetchone()
        if row is None:
            return None
        policy = LOCK_POLICIES[POLICIES[row["channel"]].lock_policy]
        started = time.perf_counter()
        try:
            key = policy.lock_key(cur, tenant_id, operation_id)
        finally:
            self.metrics.observe(tenant_id, "lock_wait", (time.perf_counter() - started) * 1000)
        if key is None or key["channel"] != row["channel"]:  # re-check binding after the lock
            raise unknown("OPERATION_INCONSISTENT", "Guard row changed while locking.")
        return key

    @staticmethod
    def _lock_op(cur, tenant_id: str, operation_id: str):
        cur.execute(
            """SELECT state, version, reason, receipt_id::text AS receipt_id, receipt, decided_at
               FROM operations WHERE tenant_id = %s AND operation_id = %s FOR UPDATE""",
            (tenant_id, operation_id),
        )
        return cur.fetchone()

    @staticmethod
    def _approval(cur, tenant_id: str, operation_id: str, *, lock: bool):
        cur.execute(
            f"""SELECT approval_id::text AS approval_id, proposal_revision, action_digest, approver_id,
                       context, policy_id, approved_at, expires_at, revoked_at, revoke_reason
                FROM approvals WHERE tenant_id = %s AND operation_id = %s {'FOR UPDATE' if lock else ''}""",
            (tenant_id, operation_id),
        )
        return cur.fetchone()

    @staticmethod
    def _order(cur, tenant_id: str, operation_id: str):
        cur.execute(
            """SELECT order_id, item_id, quantity, unit_price_minor, total_minor, currency
               FROM mock_orders WHERE tenant_id = %s AND operation_id = %s""",
            (tenant_id, operation_id),
        )
        return cur.fetchone()

    @staticmethod
    def _approval_status(approval, now: datetime) -> str:
        if approval is None:
            return "NONE"
        if approval["revoked_at"] is not None:
            return "REVOKED"
        if now >= approval["expires_at"]:
            return "EXPIRED"
        return "ACTIVE"

    def _visible(self, p: Principal, key) -> bool:
        if key is None or key["tenant_id"] != p.tenant_id:
            return False
        if key["owner_id"] == p.subject_id:
            return True
        # Tenant-wide read for approver / administrator / viewer roles of the same tenant.
        return bool(p.roles & {"approver", "administrator", "viewer"})

    def _envelope(self, cur, key, op, *, include_detail: bool) -> dict[str, Any]:
        now = self._now(cur)
        out: dict[str, Any] = {
            "contract_version": key["contract_version"],
            "operation_id": key["operation_id"],
            "proposal_revision": key["proposal_revision"],
            "action_digest": key["action_digest"],
            "lookup": "FOUND" if op is not None else "NOT_FOUND",
            "state": op["state"] if op else None,
            "version": op["version"] if op else None,
            "authority": "primary",
            "observed_at": iso(now),
            "receipt": op["receipt"] if op else None,
        }
        if include_detail:
            approval = self._approval(cur, key["tenant_id"], key["operation_id"], lock=False)
            out["proposal"] = json.loads(key["canonical_request"])
            out["approval_status"] = self._approval_status(approval, now)
            out["approval"] = None if approval is None else {
                "approval_id": approval["approval_id"],
                "approved_at": iso(approval["approved_at"]),
                "expires_at": iso(approval["expires_at"]),
                "policy_id": approval["policy_id"],
            }
            out["created_at"] = iso(key["created_at"])
            out["channel"] = key["channel"]
            out["policy_id"] = key["policy_id"]
        return out

    def _bind_invocation(self, cur, p: Principal, phase: str, runtime_request_id: str, key, args_digest: str) -> None:
        """runtime_invocations: same complete invocation key with different binding -> 409 (§7)."""
        name = RUNTIME_ACTION_FOR_PHASE[phase]
        cur.execute(
            """INSERT INTO runtime_invocations (tenant_id, action_origin, runtime_action_name, runtime_request_id,
                       operation_id, runtime_arguments_digest, proposal_revision, action_digest, actor)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING RETURNING runtime_request_id""",
            (p.tenant_id, key["action_origin"], name, runtime_request_id, key["operation_id"], args_digest,
             key["proposal_revision"], key["action_digest"], p.subject_id),
        )
        if cur.fetchone() is not None:
            return
        cur.execute(
            """SELECT operation_id::text AS operation_id, runtime_arguments_digest, proposal_revision, action_digest
               FROM runtime_invocations
               WHERE tenant_id = %s AND action_origin = %s AND runtime_action_name = %s AND runtime_request_id = %s""",
            (p.tenant_id, key["action_origin"], name, runtime_request_id),
        )
        bound = cur.fetchone()
        if (bound["operation_id"], bound["runtime_arguments_digest"], bound["proposal_revision"], bound["action_digest"]) != (
                key["operation_id"], args_digest, key["proposal_revision"], key["action_digest"]):
            raise ApiError(409, "RUNTIME_INVOCATION_CONFLICT",
                           "This runtime request ID is already bound to a different operation or arguments.")

    @staticmethod
    def _check_binding(key, revision: int, action_digest: str) -> None:
        if revision != key["proposal_revision"] or action_digest != key["action_digest"]:
            raise ApiError(409, "DIGEST_MISMATCH", "proposal_revision or action_digest does not match the stored proposal.")

    def _receipt(self, cur, key, state: str, result: dict[str, Any], decided_at: datetime) -> tuple[str, dict[str, Any]]:
        receipt_id = str(uuid.uuid4())
        return receipt_id, {
            "receipt_id": receipt_id,
            "operation_id": key["operation_id"],
            "proposal_revision": key["proposal_revision"],
            "action_digest": key["action_digest"],
            "state": state,
            "result": result,
            "decided_at": iso(decided_at),
        }

    # ------------------------------------------------------------------ catalog
    def catalog(self) -> list[dict[str, Any]]:
        with self.tx() as cur:
            cur.execute("""SELECT item_id, name, unit_price_minor, currency, max_quantity
                           FROM catalog_items WHERE active ORDER BY item_id""")
            return list(cur.fetchall())

    def preview(self, item_id: str, quantity: int) -> dict[str, Any]:
        with self.tx() as cur:
            cur.execute("SELECT * FROM catalog_items WHERE item_id = %s", (item_id,))
            item = cur.fetchone()
        if item is None or not item["active"]:
            return {"ok": False, "reason": "UNKNOWN_ITEM"}
        if quantity < 1 or quantity > item["max_quantity"]:
            return {"ok": False, "reason": "QUANTITY_OUT_OF_RANGE", "max_quantity": item["max_quantity"]}
        return {"ok": True, "item_id": item_id, "name": item["name"], "quantity": quantity,
                "unit_price_minor": item["unit_price_minor"], "total_minor": item["unit_price_minor"] * quantity,
                "currency": item["currency"], "note": "Preview only. No operation was created."}

    # ------------------------------------------------------------------ propose
    def propose(self, p: Principal, req: ProposeRequest, request_digest: str, runtime_request_id: str) -> Outcome:
        p.require("ops:propose")
        op_id = req.operation_id
        with self.tx() as cur:
            cur.execute("SELECT * FROM catalog_items WHERE item_id = %s", (req.arguments.item_id,))
            item = cur.fetchone()
            policy = BROWSER_POLICY
            canon = None
            if item is not None:
                canon = canonical.canonical_order_proposal(
                    tenant_id=p.tenant_id, operation_id=op_id, action_origin=self.action_origin,
                    item_id=item["item_id"], quantity=req.arguments.quantity,
                    unit_price_minor=item["unit_price_minor"], currency=item["currency"])
            inserted = False
            if canon is not None and item["active"] and req.arguments.quantity <= item["max_quantity"]:
                canon_text = canonical.jcs_bytes(canon).decode("utf-8")
                cur.execute(
                    """INSERT INTO operation_keys (tenant_id, operation_id, owner_id, channel, policy_id, call_id, action,
                              action_origin, contract_version, proposal_revision, request_digest, action_digest,
                              canonical_request)
                       VALUES (%s, %s, %s, %s, %s, NULL, %s, %s, %s, 1, %s, %s, %s)
                       ON CONFLICT DO NOTHING RETURNING operation_id""",
                    (p.tenant_id, op_id, p.subject_id, policy.channel, policy.policy_id, "create_demo_order",
                     self.action_origin, canonical.CONTRACT_VERSION, request_digest, canonical.digest(canon), canon_text),
                )
                inserted = cur.fetchone() is not None
                if inserted:
                    cur.execute("INSERT INTO operations (tenant_id, operation_id, state, version) VALUES (%s, %s, 'PENDING', 1)",
                                (p.tenant_id, op_id))
            key = self._lock_key(cur, p.tenant_id, op_id)
            if key is None:
                # Not stored: unknown or inactive item / quantity beyond the item limit.
                raise ApiError(422, "BUSINESS_INPUT_INVALID",
                               "item_id is not orderable or quantity exceeds the item limit; nothing was stored.")
            if key["owner_id"] != p.subject_id or key["request_digest"] != request_digest:
                # Same ID, different content or owner: never overwrite (§5).
                raise ApiError(409, "PROPOSAL_CONFLICT", "This operation_id already holds a different proposal.")
            args_digest = canonical.runtime_arguments_digest(
                "operation_propose", key["operation_id"], 1, key["action_digest"],
                item_id=req.arguments.item_id, quantity=req.arguments.quantity)
            self._bind_invocation(cur, p, "propose", runtime_request_id, key, args_digest)
            op = self._lock_op(cur, p.tenant_id, op_id)
            self._audit(cur, p.tenant_id, op_id, p.subject_id, "proposed" if inserted else "propose_replayed",
                        phase="propose", runtime_request_id=runtime_request_id,
                        detail={"action_digest": key["action_digest"]})
            env = self._envelope(cur, key, op, include_detail=True)
        return Outcome(201 if inserted else 200, env)

    # ------------------------------------------------------------------ approve
    def approve(self, p: Principal, op_id: str, req: ApproveRequest, runtime_request_id: str) -> Outcome:
        p.require("ops:approve")
        with self.tx() as cur:
            key = self._lock_key(cur, p.tenant_id, op_id)
            if not self._visible(p, key) or "approver" not in p.roles:
                raise not_available()
            self._check_binding(key, req.proposal_revision, req.action_digest)
            policy = POLICIES_BY_ID[key["policy_id"]]
            if req.context.kind != key["channel"]:
                raise ApiError(409, "CHANNEL_CONTEXT_MISMATCH", "context.kind does not match the operation's fixed channel.")
            if req.context.runtime_request_id != runtime_request_id:
                raise ApiError(409, "RUNTIME_REQUEST_MISMATCH",
                               "context.runtime_request_id must equal the X-Runtime-Request-Id header.")
            op = self._lock_op(cur, p.tenant_id, op_id)
            if op is None:
                raise self._inconsistent(p, op_id, "approve", "guard row without operation row",
                                         "Operation row is missing; no approval was created.")
            if op["state"] != "PENDING":
                env = self._envelope(cur, key, op, include_detail=True)
                raise ApiError(409, "OPERATION_TERMINAL", "The operation already has a terminal state.", envelope=env)
            args_digest = canonical.runtime_arguments_digest("operation_approve_commit", op_id, key["proposal_revision"],
                                                             key["action_digest"])
            context = req.context.model_dump()
            approval = self._approval(cur, p.tenant_id, op_id, lock=True)
            now = self._now(cur)
            status = self._approval_status(approval, now)
            if status in ("EXPIRED", "REVOKED"):
                raise ApiError(409, "APPROVAL_NOT_RENEWABLE",
                               "The approval expired or was revoked. Query, void, then create a new operation.")
            if status == "ACTIVE":
                if approval["approver_id"] == p.subject_id and approval["context"] == context \
                        and approval["action_digest"] == key["action_digest"] \
                        and approval["proposal_revision"] == key["proposal_revision"]:
                    self._bind_invocation(cur, p, "approve", runtime_request_id, key, args_digest)
                    self._audit(cur, p.tenant_id, op_id, p.subject_id, "approve_replayed", phase="approve",
                                runtime_request_id=runtime_request_id)
                    return Outcome(200, self._approval_body(approval, key))
                raise ApiError(409, "APPROVAL_CONTEXT_CONFLICT", "An active approval with a different actor or context exists.")
            self._bind_invocation(cur, p, "approve", runtime_request_id, key, args_digest)
            approval_id = str(uuid.uuid4())
            cur.execute(
                """INSERT INTO approvals (approval_id, tenant_id, operation_id, proposal_revision, action_digest, approver_id,
                          context, policy_id, approved_at, expires_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING approval_id::text AS approval_id, proposal_revision, action_digest, approver_id, context,
                             policy_id, approved_at, expires_at, revoked_at""",
                (approval_id, p.tenant_id, op_id, key["proposal_revision"], key["action_digest"], p.subject_id,
                 Jsonb(context), policy.policy_id, now, now + policy.approval_ttl),
            )
            approval = cur.fetchone()
            self._audit(cur, p.tenant_id, op_id, p.subject_id, "approved", phase="approve",
                        runtime_request_id=runtime_request_id,
                        detail={"approval_id": approval_id, "expires_at": iso(approval["expires_at"])})
        return Outcome(201, self._approval_body(approval, key))

    @staticmethod
    def _approval_body(approval, key) -> dict[str, Any]:
        return {
            "operation_id": key["operation_id"],
            "approval_id": approval["approval_id"],
            "proposal_revision": approval["proposal_revision"],
            "action_digest": approval["action_digest"],
            "policy_id": approval["policy_id"],
            "approved_at": iso(approval["approved_at"]),
            "expires_at": iso(approval["expires_at"]),
        }

    # ------------------------------------------------------------------ commit
    def commit(self, p: Principal, op_id: str, req: CommitRequest, runtime_request_id: str) -> Outcome:
        p.require("ops:commit")
        self._maybe_stall(p, op_id)
        simulate_loss = False
        with self.tx() as cur:
            key = self._lock_key(cur, p.tenant_id, op_id)
            if key is None or key["tenant_id"] != p.tenant_id or key["owner_id"] != p.subject_id:
                raise not_available()
            self._check_binding(key, req.proposal_revision, req.action_digest)
            op = self._lock_op(cur, p.tenant_id, op_id)
            if op is None:
                raise self._inconsistent(p, op_id, "commit", "guard row without operation row; commit stopped",
                                         "Operation row is missing; commit was not executed.")
            if op["state"] != "PENDING":
                # Legal terminal replay: original receipt, no write, even if the approval expired since.
                self._audit(cur, p.tenant_id, op_id, p.subject_id,
                            "late_commit_blocked" if op["state"] == "TERMINAL_REJECTED" else "commit_replayed",
                            phase="commit", runtime_request_id=runtime_request_id)
                return Outcome(200, self._envelope(cur, key, op, include_detail=True))
            approval = self._approval(cur, p.tenant_id, op_id, lock=True)
            if approval is None:
                raise ApiError(409, "APPROVAL_REQUIRED", "No approval exists for this operation.")
            if approval["approval_id"] != req.approval_id:
                raise ApiError(409, "APPROVAL_MISMATCH", "approval_id does not belong to this operation.")
            if (approval["action_digest"], approval["proposal_revision"], approval["policy_id"]) != (
                    key["action_digest"], key["proposal_revision"], key["policy_id"]):
                raise ApiError(409, "APPROVAL_MISMATCH", "Approval is not bound to the stored proposal and policy.")
            ctx = approval["context"]
            if ctx.get("kind") != key["channel"] or ctx.get("runtime_request_id") != runtime_request_id:
                raise ApiError(409, "APPROVAL_CONTEXT_CONFLICT",
                               "Commit must belong to the same runtime invocation as the approval.")
            cur.execute(
                """SELECT operation_id::text AS operation_id, action_digest FROM runtime_invocations
                   WHERE tenant_id = %s AND action_origin = %s AND runtime_action_name = 'operation_approve_commit'
                     AND runtime_request_id = %s""",
                (p.tenant_id, key["action_origin"], runtime_request_id))
            inv = cur.fetchone()
            if inv is None or inv["operation_id"] != op_id or inv["action_digest"] != key["action_digest"]:
                raise ApiError(409, "RUNTIME_INVOCATION_CONFLICT", "Runtime invocation binding not found for this commit.")
            if self._order(cur, p.tenant_id, op_id) is not None:
                raise self._inconsistent(p, op_id, "commit", "order exists while operation is PENDING",
                                         "An order exists without a matching terminal state.")
            now = self._now(cur)  # after the lock: authorization acceptance time (A13)
            status = self._approval_status(approval, now)
            proposal = json.loads(key["canonical_request"])
            if status != "ACTIVE":
                reason = "APPROVAL_EXPIRED" if status == "EXPIRED" else "APPROVAL_REVOKED"
                return self._finish(cur, p, key, op, "TERMINAL_REJECTED", {"reason": reason}, now, runtime_request_id,
                                    phase="commit", event="commit_rejected")
            args = proposal["arguments"]
            cur.execute("SELECT active, max_quantity FROM catalog_items WHERE item_id = %s", (args["item_id"],))
            item = cur.fetchone()
            if item is None or not item["active"] or args["quantity"] > item["max_quantity"]:
                return self._finish(cur, p, key, op, "TERMINAL_REJECTED", {"reason": "BUSINESS_RULE_FAILED"}, now,
                                    runtime_request_id, phase="commit", event="commit_rejected")
            cur.execute("SELECT 'DEMO-' || nextval('mock_order_number') AS order_id")
            order_id = cur.fetchone()["order_id"]
            cur.execute(
                """INSERT INTO mock_orders (order_id, tenant_id, operation_id, item_id, quantity, unit_price_minor,
                          total_minor, currency) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (order_id, p.tenant_id, op_id, args["item_id"], args["quantity"], args["unit_price_minor"],
                 args["total_minor"], args["currency"]),
            )
            result = {"order_id": order_id, "item_id": args["item_id"], "quantity": args["quantity"],
                      "total_minor": args["total_minor"], "currency": args["currency"]}
            outcome = self._finish(cur, p, key, op, "COMMITTED", result, now, runtime_request_id,
                                   phase="commit", event="committed")
            simulate_loss = self._consume_fault(cur, p, op_id, "commit_response_lost")
            if simulate_loss:
                self._audit(cur, p.tenant_id, op_id, "fault-injector", "fault_response_lost_armed", phase="commit",
                            detail={"note": "DB commit proceeds; HTTP response will be dropped by the demo injector"})
        outcome.simulate_response_loss = simulate_loss
        return outcome

    def _finish(self, cur, p: Principal, key, op, state: str, result: dict[str, Any], now: datetime,
                runtime_request_id: str | None, *, phase: str, event: str, insert: bool = False) -> Outcome:
        receipt_id, receipt = self._receipt(cur, key, state, result, now)
        if insert:
            cur.execute(
                """INSERT INTO operations (tenant_id, operation_id, state, version, reason, receipt_id, receipt, decided_at)
                   VALUES (%s, %s, %s, 1, %s, %s, %s, %s)""",
                (key["tenant_id"], key["operation_id"], state, result.get("reason"), receipt_id, Jsonb(receipt), now))
        else:
            cur.execute(
                """UPDATE operations SET state = %s, version = version + 1, reason = %s, receipt_id = %s, receipt = %s,
                          decided_at = %s WHERE tenant_id = %s AND operation_id = %s""",
                (state, result.get("reason"), receipt_id, Jsonb(receipt), now, key["tenant_id"], key["operation_id"]))
        if runtime_request_id is not None:
            cur.execute(
                """UPDATE runtime_invocations SET receipt_id = %s
                   WHERE tenant_id = %s AND action_origin = %s AND runtime_action_name = %s AND runtime_request_id = %s
                     AND receipt_id IS NULL""",
                (receipt_id, key["tenant_id"], key["action_origin"], RUNTIME_ACTION_FOR_PHASE[phase], runtime_request_id))
        self._audit(cur, key["tenant_id"], key["operation_id"], p.subject_id, event, phase=phase,
                    runtime_request_id=runtime_request_id, detail={"receipt_id": receipt_id, "state": state, **result})
        op = self._lock_op(cur, key["tenant_id"], key["operation_id"])
        return Outcome(200, self._envelope(cur, key, op, include_detail=True))

    # ------------------------------------------------------------------ void
    def void(self, p: Principal, op_id: str, req: VoidRequest, runtime_request_id: str) -> Outcome:
        p.require("ops:void")
        with self.tx() as cur:
            key = self._lock_key(cur, p.tenant_id, op_id)
            if key is None or key["tenant_id"] != p.tenant_id:
                # No guard row: ownership cannot be verified, so no tombstone is claimed (A10).
                raise not_available()
            if key["owner_id"] != p.subject_id and "administrator" not in p.roles:
                raise not_available()
            self._check_binding(key, req.proposal_revision, req.action_digest)
            args_digest = canonical.runtime_arguments_digest("operation_void", op_id, key["proposal_revision"],
                                                             key["action_digest"])
            self._bind_invocation(cur, p, "void", runtime_request_id, key, args_digest)
            op = self._lock_op(cur, p.tenant_id, op_id)
            if op is not None and op["state"] != "PENDING":
                self._audit(cur, p.tenant_id, op_id, p.subject_id, "void_replayed_terminal", phase="void",
                            runtime_request_id=runtime_request_id, detail={"state": op["state"]})
                return Outcome(200, self._envelope(cur, key, op, include_detail=True))
            if self._order(cur, p.tenant_id, op_id) is not None:
                raise self._inconsistent(p, op_id, "void", "order exists without matching terminal state; no rejection forged",
                                         "An order exists without a matching terminal state.")
            now = self._now(cur)
            approval = self._approval(cur, p.tenant_id, op_id, lock=True)
            if approval is not None and approval["revoked_at"] is None:
                cur.execute("""UPDATE approvals SET revoked_at = %s, revoke_reason = 'USER_CANCEL'
                               WHERE approval_id = %s""", (now, approval["approval_id"]))
            return self._finish(cur, p, key, op, "TERMINAL_REJECTED", {"reason": "USER_CANCEL"}, now, runtime_request_id,
                                phase="void", event="voided" if op is not None else "voided_tombstone",
                                insert=op is None)

    # ------------------------------------------------------------------ reads
    def status(self, p: Principal, op_id: str) -> Outcome:
        p.require("ops:read")
        with self.tx() as cur:
            cur.execute(
                """SELECT tenant_id, operation_id::text AS operation_id, owner_id, channel, policy_id, action, action_origin,
                          contract_version, proposal_revision, action_digest, canonical_request, created_at
                   FROM operation_keys WHERE tenant_id = %s AND operation_id = %s""", (p.tenant_id, op_id))
            key = cur.fetchone()
            if not self._visible(p, key):
                raise not_available()
            cur.execute("""SELECT state, version, receipt FROM operations WHERE tenant_id = %s AND operation_id = %s""",
                        (p.tenant_id, op_id))
            op = cur.fetchone()
            if op is None:
                self._audit(cur, p.tenant_id, op_id, p.subject_id, "consistency_alert", phase="status",
                            detail={"problem": "guard row without operation row (lookup NOT_FOUND)"})
            return Outcome(200, self._envelope(cur, key, op, include_detail=True))

    def events(self, p: Principal, op_id: str) -> Outcome:
        p.require("ops:read")
        with self.tx() as cur:
            cur.execute("SELECT tenant_id, owner_id FROM operation_keys WHERE tenant_id = %s AND operation_id = %s",
                        (p.tenant_id, op_id))
            if not self._visible(p, cur.fetchone()):
                raise not_available()
            cur.execute(
                """SELECT event_id, actor, event, phase, runtime_request_id, detail, at FROM audit_events
                   WHERE tenant_id = %s AND operation_id = %s ORDER BY event_id""", (p.tenant_id, op_id))
            rows = [{**r, "at": iso(r["at"])} for r in cur.fetchall()]
        return Outcome(200, {"operation_id": op_id, "events": rows})

    # keyset pagination (§7, Appendix F §5)
    def _sign_cursor(self, payload: dict[str, Any]) -> str:
        raw = canonical.jcs_bytes(payload)
        mac = hmac.new(self.cursor_secret, raw, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(raw + mac).decode().rstrip("=")

    def _open_cursor(self, token: str, p: Principal, scope: str) -> tuple[str, str]:
        try:
            blob = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
            raw, mac = blob[:-32], blob[-32:]
            if not hmac.compare_digest(mac, hmac.new(self.cursor_secret, raw, hashlib.sha256).digest()):
                raise ValueError("bad mac")
            data = json.loads(raw)
        except Exception as exc:  # noqa: BLE001 - any malformed cursor is refused alike
            raise ApiError(422, "CURSOR_INVALID", "The cursor is malformed.") from exc
        if (data.get("t"), data.get("s"), data.get("f")) != (p.tenant_id, p.subject_id, scope):
            raise ApiError(422, "CURSOR_INVALID", "The cursor belongs to another identity or filter.")
        return data["c"], data["o"]

    def list(self, p: Principal, *, scope: str, limit: int, cursor: str | None) -> Outcome:
        p.require("ops:read")
        if scope != "mine":
            raise ApiError(422, "SCHEMA_INVALID", "scope must be 'mine'.")
        if not 1 <= limit <= 100:
            raise ApiError(422, "SCHEMA_INVALID", "limit must be 1..100.")
        params: list[Any] = [p.tenant_id, p.subject_id]
        after = ""
        if cursor:
            c, o = self._open_cursor(cursor, p, scope)
            after = "AND (k.created_at, k.operation_id) < (%s::timestamptz, %s::uuid)"
            params += [c, o]
        params.append(limit + 1)
        with self.tx() as cur:
            cur.execute(
                f"""SELECT k.operation_id::text AS operation_id, k.created_at, k.action_digest, k.proposal_revision,
                           k.canonical_request, o.state, o.version, o.receipt
                    FROM operation_keys k LEFT JOIN operations o USING (tenant_id, operation_id)
                    WHERE k.tenant_id = %s AND k.owner_id = %s {after}
                    ORDER BY k.created_at DESC, k.operation_id DESC LIMIT %s""", params)
            rows = cur.fetchall()
            observed = self._now(cur)
        items = []
        for r in rows[:limit]:
            proposal = json.loads(r["canonical_request"])
            items.append({
                "operation_id": r["operation_id"], "created_at": r["created_at"].isoformat(),
                "proposal_revision": r["proposal_revision"], "action_digest": r["action_digest"],
                "lookup": "FOUND" if r["state"] else "NOT_FOUND", "state": r["state"], "version": r["version"],
                "arguments": proposal["arguments"], "receipt": r["receipt"],
            })
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit - 1]
            next_cursor = self._sign_cursor({"v": 1, "t": p.tenant_id, "s": p.subject_id, "f": scope,
                                             "c": last["created_at"].isoformat(), "o": last["operation_id"]})
        return Outcome(200, {"items": items, "next_cursor": next_cursor, "authority": "primary",
                             "observed_at": iso(observed)})

    def record_denial(self, p: Principal, endpoint: str, attempted_operation_id: str | None, code: str) -> None:
        try:
            with self.tx() as cur:
                self._audit(cur, p.tenant_id, None, p.subject_id, "access_denied", phase=endpoint,
                            detail={"attempted_operation_id": attempted_operation_id, "code": code})
        except ApiError:
            pass  # best effort; the denial itself is already returned to the caller

    # ------------------------------------------------------------------ demo faults (fixed scenarios only)
    @staticmethod
    def _is_sandbox(p: Principal) -> bool:
        return p.tenant_id.startswith(SANDBOX_PREFIXES)

    def arm_fault(self, p: Principal, scenario_id: str, operation_id: str | None) -> Outcome:
        if not self._is_sandbox(p):
            raise ApiError(403, "FAULTS_DISABLED", "Fault injection is limited to isolated demo tenants.")
        with self.tx() as cur:
            cur.execute("""INSERT INTO fault_arms (tenant_id, scenario_id, operation_id) VALUES (%s, %s, %s)
                           RETURNING arm_id""", (p.tenant_id, scenario_id, operation_id))
            arm_id = cur.fetchone()["arm_id"]
            self._audit(cur, p.tenant_id, operation_id, p.subject_id, "fault_armed", detail={"scenario_id": scenario_id})
        return Outcome(201, {"arm_id": arm_id, "scenario_id": scenario_id, "operation_id": operation_id})

    def release_faults(self, p: Principal) -> Outcome:
        if not self._is_sandbox(p):
            raise ApiError(403, "FAULTS_DISABLED", "Fault injection is limited to isolated demo tenants.")
        with self.tx() as cur:
            cur.execute("""UPDATE fault_arms SET released_at = clock_timestamp()
                           WHERE tenant_id = %s AND released_at IS NULL RETURNING arm_id, operation_id::text""",
                        (p.tenant_id,))
            rows = cur.fetchall()
            for r in rows:
                self._audit(cur, p.tenant_id, r["operation_id"], p.subject_id, "fault_released",
                            detail={"arm_id": r["arm_id"]})
        return Outcome(200, {"released": len(rows)})

    def _consume_fault(self, cur, p: Principal, op_id: str, scenario: str) -> bool:
        if not self._is_sandbox(p):
            return False
        cur.execute(
            """UPDATE fault_arms SET consumed_at = clock_timestamp()
               WHERE arm_id = (SELECT arm_id FROM fault_arms WHERE tenant_id = %s AND scenario_id = %s
                                 AND consumed_at IS NULL AND (operation_id IS NULL OR operation_id = %s)
                               ORDER BY arm_id LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING arm_id""", (p.tenant_id, scenario, op_id))
        return cur.fetchone() is not None

    def _maybe_stall(self, p: Principal, op_id: str) -> None:
        """commit_stalled_before_lock: wait *before* taking any lock, until released (bounded)."""
        if not self._is_sandbox(p):
            return
        with self.tx() as cur:
            if not self._consume_fault(cur, p, op_id, "commit_stalled_before_lock"):
                return
            self._audit(cur, p.tenant_id, op_id, "fault-injector", "commit_stalled", phase="commit",
                        detail={"note": "commit request held before the guard lock until released"})
        deadline = time.monotonic() + FAULT_STALL_MAX_SECONDS
        while time.monotonic() < deadline:
            with self.tx() as cur:
                cur.execute("""SELECT 1 FROM fault_arms WHERE tenant_id = %s AND scenario_id = 'commit_stalled_before_lock'
                               AND consumed_at IS NOT NULL AND released_at IS NOT NULL
                               AND (operation_id IS NULL OR operation_id = %s)
                               ORDER BY arm_id DESC LIMIT 1""", (p.tenant_id, op_id))
                if cur.fetchone() is not None:
                    self._audit(cur, p.tenant_id, op_id, "fault-injector", "commit_resumed", phase="commit")
                    return
            time.sleep(0.2)
