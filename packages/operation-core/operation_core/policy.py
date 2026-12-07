"""Fixed channel policies and lock policies (SPEC v1.1 Appendix F §1, §2, §4).

The lock order is chosen from the channel stored on the guard row at propose time. There is
no pre-lock callback: neither the model, the request body nor a hook can change it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class ChannelPolicy:
    channel: str
    policy_id: str
    approval_ttl: timedelta
    lock_policy: str


BROWSER_POLICY = ChannelPolicy(
    channel="browser_runtime",
    policy_id="browser-order-v1.1",
    approval_ttl=timedelta(seconds=300),
    lock_policy="BrowserOperationPolicy",
)

VOICE_POLICY = ChannelPolicy(
    channel="voice_dtmf",
    policy_id="voice-ticket-v1.1",
    approval_ttl=timedelta(seconds=30),
    lock_policy="VoiceOperationPolicy",
)

POLICIES = {p.channel: p for p in (BROWSER_POLICY, VOICE_POLICY)}
POLICIES_BY_ID = {p.policy_id: p for p in (BROWSER_POLICY, VOICE_POLICY)}

# Runtime action namespaces are fixed by server routing, never taken from the model.
RUNTIME_ACTION_FOR_PHASE = {
    "propose": "operation_propose",
    "approve": "operation_approve_commit",
    "commit": "operation_approve_commit",
    "void": "operation_void",
}

# Business actions resolved from a server-side whitelist (Appendix F §1).
ACTION_WHITELIST = {"create_demo_order", "ticket_new"}

ROLE_SCOPES: dict[str, frozenset[str]] = {
    "requester": frozenset({"ops:read", "ops:propose", "ops:commit", "ops:void"}),
    "approver": frozenset({"ops:read", "ops:approve"}),
    "administrator": frozenset({"ops:read", "ops:admin", "ops:void"}),
    "viewer": frozenset({"ops:read"}),
}


class BrowserOperationPolicy:
    """operation_keys -> operations / approvals / local business rows."""

    name = "BrowserOperationPolicy"

    @staticmethod
    def lock_key(cur, tenant_id: str, operation_id: str):
        cur.execute(
            """
            SELECT tenant_id, operation_id::text AS operation_id, owner_id, channel, policy_id,
                   call_id::text AS call_id, action, action_origin, contract_version,
                   proposal_revision, request_digest, action_digest, canonical_request, created_at
            FROM operation_keys
            WHERE tenant_id = %s AND operation_id = %s
            FOR UPDATE
            """,
            (tenant_id, operation_id),
        )
        return cur.fetchone()


class VoiceOperationPolicy:
    """calls guard -> operation_keys -> ... . Defined for the shared core; the Voice Ops
    release owns the ``calls`` table, so AgentTrust never routes here (its keys are browser)."""

    name = "VoiceOperationPolicy"

    @staticmethod
    def lock_key(cur, tenant_id: str, operation_id: str):  # pragma: no cover - other release
        raise NotImplementedError("VoiceOperationPolicy is provided by the Voice Ops release")


LOCK_POLICIES = {
    BrowserOperationPolicy.name: BrowserOperationPolicy,
    VoiceOperationPolicy.name: VoiceOperationPolicy,
}
