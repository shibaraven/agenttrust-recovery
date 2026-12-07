"""AgentTrust Recovery HTTP API (SPEC v1.1 §6, §14). FastAPI over the shared operation core.

Bodies are read as raw bytes and parsed strictly *before* any model conversion (§5).
"""
from __future__ import annotations

import os
import secrets
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from operation_core import canonical, validation
from operation_core.db import make_pool, migrate, migration_head
from operation_core.errors import ApiError
from operation_core.service import OperationCore, Outcome, Principal
from operation_core.strict_json import StrictJsonError, parse_strict
from operation_core.validation import SchemaError, is_canonical_uuid

from .sessions import SessionStore

SESSION_COOKIE = "at_session"
RECOVERY_COOKIE = "at_recovery"
REGISTRY_VERSION = "agenttrust-actions-1.2.0"
RUNTIME_HEADER = "x-runtime-request-id"
CSRF_HEADER = "x-csrf-token"
PUBLIC_AGENT_FILES = ("/agents/",)  # public bundle: CORS-readable, never business data
FAULT_SCENARIOS = {"commit_response_lost", "commit_stalled_before_lock"}


class Settings:
    def __init__(self) -> None:
        self.dsn = os.environ.get("AGENTTRUST_DSN", "postgresql://agenttrust_app@127.0.0.1:5433/agenttrust")
        self.migrate_dsn = os.environ.get("AGENTTRUST_MIGRATE_DSN", "")
        self.action_origin = os.environ.get("AGENTTRUST_ACTION_ORIGIN", "https://agenttrust.example")
        self.cursor_secret = os.environ.get("AGENTTRUST_CURSOR_SECRET", "").encode() or secrets.token_bytes(32)
        self.secure_cookies = os.environ.get("AGENTTRUST_SECURE_COOKIES", "1") == "1"
        self.faults_enabled = os.environ.get("AGENTTRUST_FAULTS", "0") == "1"
        self.test_identities = os.environ.get("AGENTTRUST_TEST_IDENTITIES", "0") == "1"
        self.static_dir = os.environ.get("AGENTTRUST_STATIC_DIR", "")
        self.contract_version = canonical.CONTRACT_VERSION
        self.registry_version = os.environ.get("AGENTTRUST_ACTION_REGISTRY_VERSION", REGISTRY_VERSION)
        self.manifest_path = os.environ.get("AGENTTRUST_MANIFEST_PATH", "")


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable):
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/v1/") or path.startswith("/health/"):
            response.headers["Cache-Control"] = "no-store"
        if path.startswith(PUBLIC_AGENT_FILES) and (path.endswith(".json") or "/bridge/" in path):
            # Only the public agent artifacts are cross-origin readable (§3, §14).
            response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if getattr(request.state, "identity", None):
            response.headers["X-AgentTrust-Identity"] = request.state.identity
        return response


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    if settings.migrate_dsn:
        migrate(settings.migrate_dsn)
    pool = make_pool(settings.dsn, max_size=int(os.environ.get("AGENTTRUST_POOL_MAX", "20")))
    core = OperationCore(pool, action_origin=settings.action_origin, cursor_secret=settings.cursor_secret)
    sessions = SessionStore(pool)
    app = FastAPI(title="AgentTrust Recovery API", version="1.1.0", docs_url=None, redoc_url=None,
                  openapi_url="/v1/openapi.json")
    app.add_middleware(SecurityHeaders)
    app.state.core = core
    app.state.settings = settings

    # ------------------------------------------------------------- helpers
    def error_response(err: ApiError) -> JSONResponse:
        return JSONResponse(err.body(), status_code=err.status)

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, err: ApiError):
        return error_response(err)

    async def principal(request: Request, *, write: bool, scope: str | None = None) -> Principal:
        token = request.cookies.get(SESSION_COOKIE)
        session = await run_in_threadpool(sessions.lookup, token) if token else None
        if session is None:
            raise ApiError(401, "UNAUTHENTICATED", "Sign in again; the session is missing or expired.")
        identity = session["tenant_id"] + ":" + session["subject_id"]
        request.state.identity = identity
        expected = request.headers.get("x-agenttrust-identity")
        if expected is not None and expected != identity:
            raise ApiError(409, "SESSION_IDENTITY_CHANGED", "The sandbox changed. Review the operation again.")
        if write and not secrets.compare_digest(request.headers.get(CSRF_HEADER, ""), session["csrf_token"]):
            core.metrics.observe(session["tenant_id"], "access_denied")
            raise ApiError(403, "CSRF_REJECTED", "Missing or invalid CSRF token.")
        # tenant_id comes from the authenticated session only, never from the request.
        p = Principal(session["tenant_id"], session["subject_id"], frozenset(session["roles"]), session["token_hash"])
        if scope:
            try:
                p.require(scope)  # 403 is decided before any object lookup by ID
            except ApiError:
                core.metrics.observe(p.tenant_id, "access_denied")
                raise
        return p

    async def body(request: Request, contract: str):
        raw = await request.body()
        try:
            parsed = parse_strict(raw)
        except StrictJsonError as exc:
            raise ApiError(400, "INVALID_JSON", str(exc)) from exc
        try:
            return parsed, validation.validate(contract, parsed)
        except SchemaError as exc:
            raise ApiError(422, "SCHEMA_INVALID", str(exc)) from exc

    def runtime_request_id(request: Request) -> str:
        value = request.headers.get(RUNTIME_HEADER, "")
        if not 1 <= len(value) <= 200 or not value.isprintable():
            raise ApiError(422, "SCHEMA_INVALID", "X-Runtime-Request-Id header (1-200 printable chars) is required.")
        return value

    def path_id(operation_id: str) -> str:
        if not is_canonical_uuid(operation_id):
            raise ApiError(422, "SCHEMA_INVALID", "operation_id must be a lower-case canonical UUID.")
        return operation_id

    async def call(p: Principal, endpoint: str, op_id: str | None, fn: Callable, *args, **kwargs) -> Outcome:
        started = time.perf_counter()
        try:
            outcome = await run_in_threadpool(fn, *args, **kwargs)
            if outcome.simulate_response_loss:
                core.metrics.observe(p.tenant_id, "unknown")
            return outcome
        except ApiError as err:
            if err.status >= 500:
                core.metrics.observe(p.tenant_id, "unknown")
            if err.status == 409:
                core.metrics.observe(p.tenant_id, "conflict")
            if err.status in (403, 404):
                core.metrics.observe(p.tenant_id, "access_denied")
                # Denied attempts are recorded under the caller's own tenant (A08), never the target's.
                await run_in_threadpool(core.record_denial, p, endpoint, op_id, err.code)
            raise
        finally:
            core.metrics.observe(p.tenant_id, endpoint, (time.perf_counter() - started) * 1000)

    def respond(outcome: Outcome) -> Response:
        if outcome.simulate_response_loss:
            # Demo fault: the DB transaction is committed; the HTTP answer is withheld. The browser
            # adapter treats every 5xx without a business envelope as an unknown outcome.
            return Response(status_code=502, content=b"")
        return JSONResponse(outcome.body, status_code=outcome.status)

    # ------------------------------------------------------------- health
    @app.get("/health/live")
    async def live():
        return {"status": "live"}

    @app.get("/health/ready")
    async def ready():
        def check():
            with pool.connection() as conn:
                row = conn.execute("SELECT max(name) FROM schema_migrations").fetchone()
                release = conn.execute("SELECT contract_version, action_registry FROM release_contract WHERE singleton").fetchone()
                primary = not conn.execute("SELECT pg_is_in_recovery()").fetchone()[0]
            return row[0], release, primary
        try:
            head, release, primary = await run_in_threadpool(check)
        except Exception:  # noqa: BLE001
            return JSONResponse({"status": "not_ready", "db": "unavailable"}, status_code=503)
        ok = (head == migration_head() and primary
              and release == (canonical.CONTRACT_VERSION, REGISTRY_VERSION)
              and settings.registry_version == REGISTRY_VERSION)
        manifest_file = settings.manifest_path or (str(Path(settings.static_dir) / "agents/agent-manifest.json")
                                                   if settings.static_dir else "")
        bundle_ok = None
        if manifest_file:
            import json
            try:
                actions = json.loads(Path(manifest_file).read_text("utf-8"))["actions"]
                bundle_ok = (actions.get("registryVersion") == REGISTRY_VERSION
                             and actions.get("contractVersion") == canonical.CONTRACT_VERSION
                             and actions.get("agentPermissions", {}).get("receipt_verifier")
                             == ["operation_list", "operation_status"])
            except (OSError, ValueError, KeyError):
                bundle_ok = False
            ok = ok and bundle_ok
        return JSONResponse({"status": "ready" if ok else "not_ready", "db": "primary" if primary else "replica", "migration": head,
                             "expected_migration": migration_head(), "contract_version": settings.contract_version,
                             "action_registry": settings.registry_version, "bundle_compatible": bundle_ok}, status_code=200 if ok else 503)

    # ------------------------------------------------------------- session
    def session_intent(request: Request) -> None:
        # Custom header prevents cross-site form posts; no business CORS is enabled.
        if request.headers.get("x-agenttrust-session") != "1":
            raise ApiError(403, "CSRF_REJECTED", "A same-origin session request is required.")
        origin = request.headers.get("origin")
        if origin and origin != settings.action_origin:
            raise ApiError(403, "CSRF_REJECTED", "The session origin does not match this site.")

    def recovery_cookie(resp: JSONResponse, code: str) -> JSONResponse:
        resp.set_cookie(RECOVERY_COOKIE, code, httponly=True, secure=settings.secure_cookies,
                        samesite="strict", path="/v1/session", max_age=30 * 24 * 3600)
        return resp

    def session_response(session: dict[str, Any], token: str | None) -> JSONResponse:
        resp = JSONResponse({"tenant_id": session["tenant_id"], "subject_id": session["subject_id"],
                             "roles": sorted(session["roles"]), "csrf_token": session["csrf_token"],
                             "expires_at": session["expires_at"], "faults_enabled": settings.faults_enabled
                             and session["tenant_id"].startswith(("sandbox-", "test-")),
                             "can_create_recovery_code": session.get("can_create_recovery_code", False)})
        if token:
            resp.set_cookie(SESSION_COOKIE, token, httponly=True, secure=settings.secure_cookies,
                            samesite="strict", path="/", max_age=12 * 3600)
        return resp

    @app.get("/v1/session")
    async def get_session(request: Request):
        token = request.cookies.get(SESSION_COOKIE)
        session = await run_in_threadpool(sessions.lookup, token) if token else None
        if session is None:
            raise ApiError(401, "UNAUTHENTICATED", "No active session.")
        return session_response(session, None)

    @app.post("/v1/session/demo")
    async def demo_session(request: Request):
        session_intent(request)
        # A fresh isolated sandbox tenant per visitor; the visitor is requester and approver,
        # and the backend still records proposer and approver separately.
        raw = await request.body()
        if raw.strip():
            try:
                parse_strict(raw)
            except StrictJsonError as exc:
                raise ApiError(400, "INVALID_JSON", str(exc)) from exc
        token, session, code = await run_in_threadpool(sessions.create_sandbox)
        resp = session_response(session, token)
        # Only explicit sandbox creation reveals the code, once. No agent tool returns it.
        import json
        payload = json.loads(resp.body)
        payload["recovery_code"] = code
        resp.body = json.dumps(payload).encode()
        resp.headers["content-length"] = str(len(resp.body))
        return recovery_cookie(resp, code)

    @app.post("/v1/session/resume")
    async def resume_session(request: Request):
        session_intent(request)
        restored = await run_in_threadpool(sessions.restore, request.cookies.get(RECOVERY_COOKIE, ""))
        if restored is None:
            raise ApiError(401, "RECOVERY_REQUIRED", "Enter your private recovery code to restore the original sandbox.")
        token, session = restored
        return session_response(session, token)

    @app.post("/v1/session/recovery-code")
    async def enroll_recovery(request: Request):
        session_intent(request)
        p = await principal(request, write=True, scope="ops:propose")
        try:
            parsed = parse_strict((await request.body()) or b"{}")
        except StrictJsonError as exc:
            raise ApiError(400, "INVALID_JSON", str(exc)) from exc
        if parsed != {}:
            raise ApiError(422, "SCHEMA_INVALID", "No identity or other fields are accepted.")
        code = await run_in_threadpool(sessions.enroll_recovery, p.session_id)
        return recovery_cookie(JSONResponse({"recovery_code": code}), code)

    @app.post("/v1/session/restore")
    async def restore_session(request: Request):
        session_intent(request)
        try:
            parsed = parse_strict(await request.body())
        except StrictJsonError as exc:
            raise ApiError(400, "INVALID_JSON", str(exc)) from exc
        if not isinstance(parsed, dict) or set(parsed) != {"recovery_code"} or not isinstance(parsed["recovery_code"], str):
            raise ApiError(422, "SCHEMA_INVALID", "Only a recovery_code string is accepted.")
        restored = await run_in_threadpool(sessions.restore, parsed["recovery_code"])
        if restored is None:
            raise ApiError(401, "RECOVERY_REQUIRED", "The recovery code was not accepted.")
        token, session = restored
        return recovery_cookie(session_response(session, token), parsed["recovery_code"])

    if settings.test_identities:
        @app.post("/v1/session/test-login")
        async def test_login(request: Request):
            parsed = parse_strict(await request.body())
            tenant, subject, roles = parsed["tenant_id"], parsed["subject_id"], parsed["roles"]
            if not tenant.startswith("test-"):
                raise ApiError(403, "FORBIDDEN", "test identities only")
            token, session = await run_in_threadpool(sessions.create, tenant, subject, roles)
            return session_response(session, token)

    # ------------------------------------------------------------- catalog (public data)
    @app.get("/v1/catalog")
    async def catalog():
        return {"items": await run_in_threadpool(core.catalog), "currency_unit": "minor"}

    @app.get("/v1/catalog/preview")
    async def preview(item_id: str, quantity: str):
        if not quantity.isdigit() or len(quantity) > 3:
            raise ApiError(422, "SCHEMA_INVALID", "quantity must be an integer 1..100")
        return await run_in_threadpool(core.preview, item_id, int(quantity))

    # ------------------------------------------------------------- operations
    @app.post("/v1/operations")
    async def propose(request: Request):
        p = await principal(request, write=True, scope="ops:propose")
        rid = runtime_request_id(request)
        parsed, req = await body(request, "propose-request")
        request_digest = canonical.digest(parsed)
        return respond(await call(p, "propose", req.operation_id, core.propose, p, req, request_digest, rid))

    @app.post("/v1/operations/{operation_id}/approve")
    async def approve(operation_id: str, request: Request):
        p = await principal(request, write=True, scope="ops:approve")
        op = path_id(operation_id)
        rid = runtime_request_id(request)
        _, req = await body(request, "approve-request")
        return respond(await call(p, "approve", op, core.approve, p, op, req, rid))

    @app.post("/v1/operations/{operation_id}/commit")
    async def commit(operation_id: str, request: Request):
        p = await principal(request, write=True, scope="ops:commit")
        op = path_id(operation_id)
        rid = runtime_request_id(request)
        _, req = await body(request, "commit-request")
        return respond(await call(p, "commit", op, core.commit, p, op, req, rid))

    @app.post("/v1/operations/{operation_id}/void")
    async def void(operation_id: str, request: Request):
        p = await principal(request, write=True, scope="ops:void")
        op = path_id(operation_id)
        rid = runtime_request_id(request)
        _, req = await body(request, "void-request")
        return respond(await call(p, "void", op, core.void, p, op, req, rid))

    @app.get("/v1/operations/{operation_id}")
    async def status(operation_id: str, request: Request):
        p = await principal(request, write=False, scope="ops:read")
        op = path_id(operation_id)
        return respond(await call(p, "status", op, core.status, p, op))

    @app.get("/v1/operations/{operation_id}/events")
    async def events(operation_id: str, request: Request):
        p = await principal(request, write=False, scope="ops:read")
        op = path_id(operation_id)
        return respond(await call(p, "events", op, core.events, p, op))

    @app.get("/v1/operations")
    async def list_ops(request: Request, scope: str = "mine", limit: str = "50", cursor: str | None = None):
        p = await principal(request, write=False, scope="ops:read")
        if not limit.isdigit():
            raise ApiError(422, "SCHEMA_INVALID", "limit must be an integer 1..100")
        return respond(await run_in_threadpool(core.list, p, scope=scope, limit=int(limit), cursor=cursor))

    @app.get("/v1/metrics")
    async def metrics(request: Request):
        p = await principal(request, write=False, scope="ops:read")
        result = core.metrics.snapshot(p.tenant_id)
        def convergence():
            with core.tx() as cur:
                cur.execute("""SELECT count(*) AS completed,
                    percentile_cont(0.95) WITHIN GROUP
                      (ORDER BY extract(epoch FROM (o.decided_at-k.created_at))*1000) AS p95_ms
                    FROM operations o JOIN operation_keys k USING (tenant_id, operation_id)
                    WHERE o.tenant_id=%s AND o.state <> 'PENDING'""", (p.tenant_id,))
                return cur.fetchone()
        result["terminal_convergence"] = await run_in_threadpool(convergence)
        return result

    # ------------------------------------------------------------- demo faults (fixed scenario IDs)
    @app.post("/v1/demo/faults")
    async def arm_fault(request: Request):
        if not settings.faults_enabled:
            raise ApiError(403, "FAULTS_DISABLED", "Fault injection is disabled on this deployment.")
        p = await principal(request, write=True)
        try:
            parsed = parse_strict(await request.body())
        except StrictJsonError as exc:
            raise ApiError(400, "INVALID_JSON", str(exc)) from exc
        if not isinstance(parsed, dict) or set(parsed) - {"scenario_id", "operation_id"} \
                or parsed.get("scenario_id") not in FAULT_SCENARIOS:
            raise ApiError(422, "SCHEMA_INVALID", f"scenario_id must be one of {sorted(FAULT_SCENARIOS)}")
        op = parsed.get("operation_id")
        if op is not None and not is_canonical_uuid(op):
            raise ApiError(422, "SCHEMA_INVALID", "operation_id must be a canonical UUID")
        return respond(await run_in_threadpool(core.arm_fault, p, parsed["scenario_id"], op))

    @app.post("/v1/demo/faults/release")
    async def release_faults(request: Request):
        if not settings.faults_enabled:
            raise ApiError(403, "FAULTS_DISABLED", "Fault injection is disabled on this deployment.")
        p = await principal(request, write=True)
        return respond(await run_in_threadpool(core.release_faults, p))

    # ------------------------------------------------------------- optional static hosting (single-process demo)
    if settings.static_dir:
        root = Path(settings.static_dir).resolve()

        @app.api_route("/{path:path}", methods=["GET", "HEAD"])
        async def static(path: str):
            target = (root / path).resolve()
            if target.is_dir():
                target = target / "index.html"
            if not target.is_relative_to(root) or not target.is_file():
                return JSONResponse({"error": {"code": "NOT_FOUND"}}, status_code=404)
            # Windows registry MIME associations can label .mjs as text/plain.
            media_type = "text/javascript" if target.suffix in (".js", ".mjs") else None
            return FileResponse(target, media_type=media_type)

    return app
