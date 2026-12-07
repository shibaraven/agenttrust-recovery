"""Cookie sessions. The cookie holds a random token; the DB stores only its SHA-256."""
from __future__ import annotations

import hashlib
import secrets
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from operation_core.errors import ApiError, unknown

ALLOWED_ROLES = {"requester", "approver", "administrator", "viewer"}


class SessionStore:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def create_sandbox(self) -> tuple[str, dict[str, Any], str]:
        recovery_code = secrets.token_urlsafe(32)
        tenant = "sandbox-" + secrets.token_hex(12)
        subject = "visitor-" + secrets.token_hex(12)
        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO sandbox_identities (recovery_hash, tenant_id, subject_id) VALUES (%s, %s, %s)",
                (self._hash(recovery_code), tenant, subject))
            conn.commit()
        token, session = self.create(tenant, subject, ["requester", "approver"])
        return token, session, recovery_code

    def restore(self, recovery_code: str) -> tuple[str, dict[str, Any]] | None:
        if not isinstance(recovery_code, str) or not 40 <= len(recovery_code) <= 100:
            return None
        try:
            with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT tenant_id, subject_id FROM sandbox_identities WHERE recovery_hash = %s",
                            (self._hash(recovery_code),))
                row = cur.fetchone()
                conn.commit()
            if row:
                return self.create(row["tenant_id"], row["subject_id"], ["requester", "approver"])
        except (psycopg.OperationalError, PoolTimeout) as exc:
            raise unknown() from exc
        return None

    def create(self, tenant_id: str, subject_id: str, roles: list[str]) -> tuple[str, dict[str, Any]]:
        if not roles or set(roles) - ALLOWED_ROLES:
            raise ValueError("invalid roles")
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """INSERT INTO sessions (token_hash, tenant_id, subject_id, roles, csrf_token, expires_at)
                   VALUES (%s, %s, %s, %s, %s, clock_timestamp() + interval '12 hours')
                   RETURNING token_hash, tenant_id, subject_id, roles, csrf_token, expires_at""",
                (self._hash(token), tenant_id, subject_id, sorted(set(roles)), csrf))
            row = cur.fetchone()
            conn.commit()
        row["expires_at"] = row["expires_at"].isoformat()
        return token, row

    def enroll_recovery(self, token_hash: str) -> str:
        """One-time enrollment for an authenticated, unambiguous legacy sandbox owner."""
        code = secrets.token_urlsafe(32)
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT tenant_id, subject_id, roles FROM sessions WHERE token_hash=%s "
                        "AND expires_at > clock_timestamp() FOR UPDATE", (token_hash,))
            row = cur.fetchone()
            if row is None:
                raise ApiError(401, "UNAUTHENTICATED", "The original session has expired.")
            if not row["tenant_id"].startswith("sandbox-") or set(row["roles"]) != {"requester", "approver"}:
                raise ApiError(403, "RECOVERY_NOT_ELIGIBLE", "Only a sandbox owner can enroll recovery.")
            cur.execute("SELECT 1 FROM sessions WHERE tenant_id=%s AND subject_id<>%s LIMIT 1",
                        (row["tenant_id"], row["subject_id"]))
            if cur.fetchone():
                raise ApiError(403, "RECOVERY_NOT_ELIGIBLE", "This sandbox has multiple owners; contact its administrator.")
            cur.execute("""INSERT INTO sandbox_identities (recovery_hash, tenant_id, subject_id)
                           VALUES (%s,%s,%s) ON CONFLICT (tenant_id) DO NOTHING RETURNING recovery_hash""",
                        (self._hash(code), row["tenant_id"], row["subject_id"]))
            if not cur.fetchone():
                raise ApiError(409, "RECOVERY_ALREADY_EXISTS", "Recovery is already enrolled. Use the saved code.")
            conn.commit()
        return code

    def lookup(self, token: str) -> dict[str, Any] | None:
        if not token or len(token) > 100:
            return None
        try:
            with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """SELECT s.token_hash, s.tenant_id, s.subject_id, s.roles, s.csrf_token, s.expires_at,
                        NOT EXISTS (SELECT 1 FROM sandbox_identities i WHERE i.tenant_id=s.tenant_id)
                        AND NOT EXISTS (SELECT 1 FROM sessions other WHERE other.tenant_id=s.tenant_id
                                        AND other.subject_id<>s.subject_id) AS unenrolled
                       FROM sessions s WHERE s.token_hash = %s AND s.expires_at > clock_timestamp()""", (self._hash(token),))
                row = cur.fetchone()
                conn.commit()
        except (psycopg.OperationalError, PoolTimeout) as exc:
            # The identity cannot be checked right now: UNKNOWN, never "signed out" or "not found".
            raise unknown() from exc
        if row:
            row["expires_at"] = row["expires_at"].isoformat()
            row["can_create_recovery_code"] = (row.pop("unenrolled") and row["tenant_id"].startswith("sandbox-")
                                                and set(row["roles"]) == {"requester", "approver"})
        return row
