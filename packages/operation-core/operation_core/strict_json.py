"""Strict JSON parsing at the raw-bytes layer (SPEC v1.1 §5, Appendix F "嚴格輸入流程").

The default ``json.loads`` silently keeps the last duplicate key, accepts NaN/Infinity and
turns ``1.0`` into a float. All of that must be rejected *before* any model conversion,
so this module parses raw bytes itself with the documented hooks.
"""
from __future__ import annotations

import json
from typing import Any

MAX_BODY_BYTES = 64 * 1024
MAX_DEPTH = 8
# Integers must stay inside the I-JSON / JCS safe range (Appendix F: <= 2^53-1).
MAX_SAFE_INTEGER = 2**53 - 1


class StrictJsonError(ValueError):
    """Raised for any body the strict parser refuses. Maps to HTTP 400 INVALID_JSON."""


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise StrictJsonError(f"duplicate key: {key!r}")
        seen[key] = value
    return seen


def _reject_constant(name: str) -> Any:
    raise StrictJsonError(f"non-finite number not allowed: {name}")


def _reject_float(text: str) -> Any:
    # The business contract only uses integers; 1.0, 1e0, 0.5 are all refused.
    raise StrictJsonError(f"non-integer number representation not allowed: {text}")


def _parse_int(text: str) -> int:
    value = int(text)
    if abs(value) > MAX_SAFE_INTEGER:
        raise StrictJsonError("integer outside the JCS safe range")
    return value


def _depth(value: Any, level: int = 1) -> int:
    if isinstance(value, dict):
        if level > MAX_DEPTH:
            raise StrictJsonError("object nesting too deep")
        return max([level] + [_depth(v, level + 1) for v in value.values()])
    if isinstance(value, list):
        if level > MAX_DEPTH:
            raise StrictJsonError("array nesting too deep")
        return max([level] + [_depth(v, level + 1) for v in value])
    return level - 1


def parse_strict(raw: bytes) -> Any:
    """Parse request bytes or raise :class:`StrictJsonError`.

    Order: size limit -> strict UTF-8 -> JSON with duplicate/NaN/float hooks -> depth.
    """
    if not isinstance(raw, (bytes, bytearray)):
        raise StrictJsonError("body must be bytes")
    if len(raw) > MAX_BODY_BYTES:
        raise StrictJsonError("body exceeds 64 KiB")
    if raw[:3] == b"\xef\xbb\xbf":
        raise StrictJsonError("byte order mark not allowed")
    try:
        text = bytes(raw).decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise StrictJsonError("body is not valid UTF-8") from exc
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
        raise StrictJsonError("lone surrogate")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
            parse_float=_reject_float,
            parse_int=_parse_int,
        )
    except StrictJsonError:
        raise
    except (ValueError, RecursionError) as exc:
        raise StrictJsonError("malformed JSON") from exc
    # Escaped lone surrogates ("\\ud800") survive decoding; refuse them in all strings.
    _check_strings(value)
    _depth(value)
    return value


def _check_strings(value: Any) -> None:
    if isinstance(value, str):
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            raise StrictJsonError("lone surrogate in string")
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_strings(k)
            _check_strings(v)
    elif isinstance(value, list):
        for v in value:
            _check_strings(v)
