"""Schema validation: JSON Schema (with an *enabled* FormatChecker) then Pydantic strict.

SPEC v1.1 §5: parser rejection -> 400, schema rejection -> 422. The ``format`` keyword in a
schema is only an annotation unless a FormatChecker is passed, so we pass one and the test
suite proves an invalid UUID is refused (A21).
"""
from __future__ import annotations

import json
import re
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, Union

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

CONTRACTS_DIR = Path(__file__).resolve().parents[2] / "contracts" / "schemas"

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class SchemaError(ValueError):
    """Raised when a parsed body violates the contract. Maps to HTTP 422 SCHEMA_INVALID."""


def is_canonical_uuid(value: Any) -> bool:
    """Lower-case, hyphenated, parseable UUID string. Kept as a strict string, checked explicitly."""
    if not isinstance(value, str) or not UUID_RE.fullmatch(value):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


@lru_cache(maxsize=None)
def _validator(name: str) -> jsonschema.Draft202012Validator:
    schema = json.loads((CONTRACTS_DIR / f"{name}.schema.json").read_text("utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())


from .models_generated import ProposeRequest, ApproveRequest, CommitRequest, VoidRequest


_MODELS: dict[str, type[BaseModel]] = {
    "propose-request": ProposeRequest,
    "approve-request": ApproveRequest,
    "commit-request": CommitRequest,
    "void-request": VoidRequest,
}

_UUID_FIELDS: dict[str, list[tuple[str, ...]]] = {
    "propose-request": [("operation_id",)],
    "approve-request": [("context", "call_id"), ("context", "confirmation_event_id")],
    "commit-request": [("approval_id",)],
    "void-request": [],
}


def validate(name: str, data: Any) -> BaseModel:
    """Validate a strictly parsed body against contract ``name`` or raise :class:`SchemaError`."""
    validator = _validator(name)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.absolute_path) or "(root)"
        raise SchemaError(f"{where}: {first.message}")
    for path in _UUID_FIELDS[name]:
        node: Any = data
        for part in path:
            node = node.get(part) if isinstance(node, dict) else None
        if node is not None and not is_canonical_uuid(node):
            raise SchemaError(f"{'/'.join(path)}: not a lower-case canonical UUID")
    try:
        return _MODELS[name].model_validate(data, strict=True)
    except ValidationError as exc:
        raise SchemaError(exc.errors()[0]["msg"]) from exc
