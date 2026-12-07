# AgentTrust Recovery

[![AgentTrust acceptance](https://github.com/shibaraven/agenttrust-recovery/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/shibaraven/agenttrust-recovery/actions/workflows/ci.yml)

**Interrupted agent operations get a verifiable result or a definite termination.**
An open agentic website for the Cognizant Open Agentic Web Challenge (MVP Profile 0.3).

When an AI agent is placing an order and the connection drops, the tab closes or the
response is lost, the visitor usually cannot tell whether the order happened. Retrying
risks a duplicate; giving up risks a silent order. AgentTrust Recovery makes the outcome
checkable and the termination definite:

- **Exact proposals.** The server prices an immutable proposal and binds it with an
  RFC 8785 (JCS) SHA-256 `action_digest`. Approval, commit and receipt are bound to it.
- **Runtime-owned confirmation.** Every persistent write is a runtime-registered
  `irreversible` site action. Before it runs, the confirmation callback reads the stored
  proposal from the server and shows it; a mismatch or a read failure stops the call.
- **Atomic commit and atomic void.** Both take the same permanent guard-row lock. Exactly one
  terminal state wins; a late commit after a void is blocked by the termination record.
- **Honest unknowns.** A lost response is shown as *unknown*, never as failure, and is never
  resent automatically. A reload recovers the original receipt from the primary database.

Two browser agents run in the visitor's browser on the pinned official runtime:
`recovery_front` (proposes and submits) and `receipt_verifier` (reads receipts only).
A second origin, the **Consumables Directory**, publishes its own agent network; after the
visitor consents, it runs in the caller's browser and reads public reference data through
its action bridge. The visitor's LLM key never reaches it.

## Guarantee boundary

Within one PostgreSQL database and for writes that follow the shared lock protocol, each
`tenant_id + operation_id` produces at most one local demo order, and its terminal state is
irreversible. Not covered: cross-database transactions, real payments or shipping,
third-party irreversible APIs, semantic de-duplication across different operation IDs,
a compromised backend or database administrator. Demo data is synthetic.

## Repository layout

```
apps/agenttrust-web        React workbench + public agent bundle (public/agents/)
apps/agenttrust-peer       Second origin: Consumables Directory (static agent site)
services/agenttrust-api    FastAPI HTTP API
packages/operation-core    Policies, guard lock, propose/approve/commit/void, migrations
packages/contracts         Contract v1.1 JSON Schemas and OpenAPI
tests/backend              Real-PostgreSQL acceptance tests (A01–A23 backend side)
tests/e2e                  Chrome E2E on the real runtime (scripted LLM responder)
tests/unit                 Runtime permission and client recovery regressions
.github/workflows/ci.yml    Contract, build, tests, evidence and container smoke checks
deploy/agenttrust          Compose + Caddy (HTTPS, two hosts)
third_party/agentify-website  Official runtime + build tools, pinned, unchanged
apps/voiceops-console, services/voice-gateway, packages/mock-fms, deploy/voiceops
                           Reserved for the separate Voice Ops release
```

## Run locally

On Windows with **PowerShell 7 and Docker Desktop running**, no local PostgreSQL, Python,
Node, Git account or API key is needed to start the workbench:

```powershell
.\scripts\Start-AgentTrust.ps1
.\scripts\Get-AgentTrustStatus.ps1
.\scripts\Stop-AgentTrust.ps1
```

Start opens both loopback sites and waits for primary readiness. Stop preserves the
`agenttrust-dev_devdata` volume. Add `-OpenBrowser` to Start to open the workbench.
Use `.\scripts\Verify-AgentTrust.ps1` for isolated two-origin HTTPS acceptance followed
by the full Linux CI rehearsal; those test databases are disposable and separate from the demo.
See [deployment instructions](docs/DEPLOYMENT.md) and [recorded acceptance](docs/ACCEPTANCE.md).
For public hosting, follow the [account, DNS and HTTPS checklist (繁體中文)](docs/PUBLIC_DEPLOYMENT_ZH-TW.md).

For a native development environment:

Requirements: Python 3.12+, Node 22+, PostgreSQL 16.

```bash
pip install -r services/agenttrust-api/requirements.lock
createdb agenttrust_dev                     # as a PostgreSQL superuser
node scripts/build-agents.mjs               # local origins 127.0.0.1:8700 + localhost:8701
(cd apps/agenttrust-web && npm ci && npm run build)
AGENTTRUST_PG=postgresql://postgres@127.0.0.1:5432 ./scripts/dev-up.sh
```

Open http://127.0.0.1:8700/. Each visitor gets an isolated sandbox tenant (requester +
approver; the backend still records proposer and approver separately). The buttons work
without an LLM key; the chat needs a BYOK key in **⚙ AI model settings** (hosted Otari is the
default router).

### Recovery identity

Save the recovery code shown once under **Keep or restore your sandbox**. A private recovery
cookie renews an expired session for the same tenant and owner. If cookies are cleared,
enter the saved code; the UI will not silently create a different tenant. **New sandbox** is
an explicit identity change. The local operation index is scoped to the authenticated
identity, contains no credentials and keeps unresolved IDs until authoritative resolution.
A complete primary list is required before starting another proposal. Unknown writes are
never resent automatically; an explicit proposal resend keeps the original ID and input.

Tabs coordinate session creation and new proposals with Web Locks. Changing sandboxes
closes old confirmations, clears the other tabs' views and rejects delayed responses for
the earlier identity. A still-authenticated legacy sandbox owner can use **Create recovery
code** without replacing their original operations. An expired legacy session without any
recovery credential cannot be recovered through this enrollment path.

### Fixed fault scenarios (sandbox tenants only)

| Scenario | Effect |
|---|---|
| `commit_response_lost` | the commit is stored in the database, then the HTTP response is withheld (502, empty) |
| `commit_stalled_before_lock` | the commit request is held before it takes any lock, until released (max 60 s) |

No SQL, URL or delay parameters are accepted.

## Tests

Install the locked test dependencies and browser, then run from the repository root:

```bash
python -m pip install -r tests/requirements.lock
python -m playwright install chromium
node scripts/build-agents.mjs --check
node scripts/generate-contracts.mjs --check
node scripts/check-compatibility.mjs
node --test tests/unit/recovery.test.mjs
python -m pytest tests/backend -q
python -m pytest tests/e2e -q
```

PostgreSQL and built static assets are required. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
for environment variables, Windows support, artifact collection and the clean deployment test.
Hosted GitHub Actions has [passed all 137 tests, deployment and local HTTPS checks](https://github.com/shibaraven/agenttrust-recovery/actions/runs/47769823810).
The [archived evidence](docs/evidence/public-deployment-prep-20261207/README.md) records the exact tested
commit and the initial CI permission failure that was fixed before acceptance.

Latest recorded results and the A01–A23 status: [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md).

## API (same origin, cookie session + CSRF, `Cache-Control: no-store`)

| Method | Path | Notes |
|---|---|---|
| POST | `/v1/operations` | propose; 201 new / 200 original; 409 different content |
| POST | `/v1/operations/{id}/approve` | 201 / 200 same approval; 409 conflict, not renewable, or terminal + envelope |
| POST | `/v1/operations/{id}/commit` | 200 COMMITTED or TERMINAL_REJECTED receipt; replay returns the original |
| POST | `/v1/operations/{id}/void` | 200 original terminal or new rejection; never forges one |
| GET | `/v1/operations/{id}` | primary only; NOT_FOUND ≠ failure |
| GET | `/v1/operations?scope=mine&cursor=` | keyset paging, signed cursor bound to identity |
| GET | `/v1/operations/{id}/events` | audit timeline |
| GET | `/v1/metrics` | authenticated tenant counters, latency and durable convergence |
| POST | `/v1/session/resume`, `/v1/session/restore` | restore the same sandbox using the private cookie or saved recovery code |
| GET | `/health/live`, `/health/ready` | ready checks DB, migration, contract and action registry versions |

Writes require `X-Runtime-Request-Id` (from the runtime executor's `context.requestId`);
it correlates runtime invocations and is **not** a cryptographic proof of confirmation.
Errors: 400 parser, 422 schema, 401, 403 scope, 404 not available (no existence leak),
409 conflict, 503 unknown.

## Versions

See [compatibility.lock.json](compatibility.lock.json): runtime and spec from
cognizant-ai-labs/agentic-web commit `e648b7e` (MVP Profile 0.3), contract 1.1,
PostgreSQL 16, lockfile hashes. The upstream source is unchanged. Served copies include the reproducible per-agent
permission extension in `scripts/runtime-policy.mjs`; `check-compatibility.mjs` verifies
both copies, generated contracts and dependency hashes.

## Submission materials

[Acceptance](docs/ACCEPTANCE.md) · [Deployment](docs/DEPLOYMENT.md) ·
[English submission draft](docs/SUBMISSION.md) · [Two-minute storyboard](docs/DEMO_SCRIPT.md).
Source: [shibaraven/agenttrust-recovery](https://github.com/shibaraven/agenttrust-recovery).
Public hosting, a real-provider run and the participant video remain release steps.

## License

Apache-2.0 for this project's code. The vendored runtime and tools keep their own
license (`third_party/agentify-website/LICENSE-agentic-web`, `runtime/LICENSE.txt`).
