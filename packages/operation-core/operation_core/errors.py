"""Shared error semantics (SPEC v1.1 §6, Appendix F §3)."""
from __future__ import annotations

from typing import Any


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "", envelope: dict[str, Any] | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message or code
        self.envelope = envelope

    def body(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": {"code": self.code, "message": self.message}}
        if self.envelope is not None:
            out["envelope"] = self.envelope
        if self.status == 503:
            # 503 never means "the write did not happen" (Appendix F §3).
            out["observation"] = "UNKNOWN"
        return out


def not_available() -> ApiError:
    # Same public response for "not yours", "other tenant" and "key does not exist".
    return ApiError(404, "OBJECT_NOT_AVAILABLE", "The operation is not available to this session.")


def unknown(code: str = "AUTHORITY_UNAVAILABLE", message: str = "The authoritative state could not be determined.") -> ApiError:
    return ApiError(503, code, message)
