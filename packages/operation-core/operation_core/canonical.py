"""RFC 8785 (JCS) canonicalization and SHA-256 digests (SPEC v1.1 §5).

Uses the ``rfc8785`` implementation, not ``json.dumps(sort_keys=True)``, which is not JCS.
Inputs are only ever strictly parsed JSON with integers inside the safe range.
"""
from __future__ import annotations

import hashlib
from typing import Any

import rfc8785

CONTRACT_VERSION = "1.1"


def jcs_bytes(value: Any) -> bytes:
    return rfc8785.dumps(value)


def digest(value: Any) -> str:
    """Lower-case hex SHA-256 of the JCS form of ``value``."""
    return hashlib.sha256(jcs_bytes(value)).hexdigest()


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_order_proposal(
    *,
    tenant_id: str,
    operation_id: str,
    action_origin: str,
    item_id: str,
    quantity: int,
    unit_price_minor: int,
    currency: str,
) -> dict[str, Any]:
    """The immutable proposal envelope whose JCS digest is ``action_digest`` (SPEC §5 example)."""
    return {
        "contract_version": CONTRACT_VERSION,
        "tenant_id": tenant_id,
        "operation_id": operation_id,
        "proposal_revision": 1,
        "action": "create_demo_order",
        "action_origin": action_origin,
        "arguments": {
            "item_id": item_id,
            "quantity": quantity,
            "unit_price_minor": unit_price_minor,
            "total_minor": unit_price_minor * quantity,
            "currency": currency,
        },
    }


def runtime_arguments_digest(action_name: str, operation_id: str, proposal_revision: int, action_digest: str,
                             item_id: str | None = None, quantity: int | None = None) -> str:
    """Digest of the arguments the runtime showed for review (§7). Distinct from action_digest.

    operation_propose reviews {item_id, quantity}; the other writes review
    {operation_id, proposal_revision, action_digest}.
    """
    if action_name == "operation_propose":
        return digest({"item_id": item_id, "quantity": quantity})
    return digest({
        "operation_id": operation_id,
        "proposal_revision": proposal_revision,
        "action_digest": action_digest,
    })
