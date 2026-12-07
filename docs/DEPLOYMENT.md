# Deployment and release checks

## Windows one-command workflow

Requires PowerShell 7 and a running Docker Desktop Linux engine. Run from the repository
root; the scripts also work by absolute path from another directory.

```powershell
.\scripts\Start-AgentTrust.ps1          # optional: -OpenBrowser
.\scripts\Get-AgentTrustStatus.ps1     # optional: -Json
.\scripts\Stop-AgentTrust.ps1
.\scripts\Verify-AgentTrust.ps1        # HTTPS first, then Linux
```

The demo binds only `127.0.0.1:8700` and `127.0.0.1:8701`. Use
`http://127.0.0.1:8700/` for AgentTrust and `http://localhost:8701/` for the
directory. No host PostgreSQL or Python/Node installation is required. The first build
downloads locked dependencies and images; allow several minutes. Workbench buttons use
the real runtime without an LLM key. Chat requires BYOK later.

Stop removes only the `agenttrust-dev` containers/network and retains
`agenttrust-dev_devdata`; restarting reruns idempotent migrations and preserves
sandboxes and receipts. Save the recovery code for use if browser cookies are lost.
The development credentials are fixed local fixtures; do not expose this Compose file
as a public deployment. The production configuration below requires separate secrets.

`Verify-AgentTrust.ps1 -Suite Https` builds the production API/web images and runs
`https://agenttrust.localhost:8443` and `https://directory.localhost:8443`.
Caddy's local CA is trusted **only in the disposable verification container**. Python
and Chromium validate the chain and hostname; certificate checking is never disabled.
The test uses resolver rules inside Chromium, so it does not edit Windows hosts or its
trust store. Tests exercise the production CSP, public-only CORS, secure cookies,
confirmation, lost-response recovery, consent and the peer bridge. These are local TLS
checks, not proof of public DNS/reachability.

`Verify-AgentTrust.ps1 -Suite Linux` runs Ubuntu 24.04, Node 22, Python 3.12,
PostgreSQL 16 and actual Chromium. It invokes the same `scripts/verify-linux.py`
pipeline as GitHub Actions: generated bundles/contracts, compatibility, Node regressions,
frontend build, backend races and browser E2E. Both suites save evidence in
`test-results/https/` or `test-results/linux-ci/` and remove their own disposable
containers/volumes even on failure. They preserve the demo volume.

The Windows lifecycle/receipt-persistence proof is repeatable with the locked test
dependencies and Chrome installed:
`.\.venv\Scripts\python.exe scripts/verify-windows-demo.py`.
It starts, orders through the real confirmation, stops, restarts, verifies the identical
receipt and stops again. Evidence contains no recovery code or session token.

## Local verification

Run from the repository root. Use Python 3.12+, Node 22+ and an isolated PostgreSQL
superuser connection. Tests create random temporary databases and drop only those databases.
The application itself connects as the restricted `agenttrust_app` role.

```bash
python -m pip install -r tests/requirements.lock
python -m playwright install chromium
npm ci --ignore-scripts --prefix apps/agenttrust-web
node scripts/build-agents.mjs
node scripts/generate-contracts.mjs --check
node scripts/check-compatibility.mjs
npm run build --prefix apps/agenttrust-web
node --test --test-reporter=junit --test-reporter-destination=test-results/unit-junit.xml tests/unit/recovery.test.mjs
python -m pytest tests/backend -q --junitxml=test-results/backend-junit.xml
python -m pytest tests/e2e -q --junitxml=test-results/e2e-junit.xml
python scripts/record-evidence.py
```

Create `test-results/` before the Node JUnit command. Set `AGENTTRUST_TEST_PG` to a
superuser URL **without a database path**, e.g. `postgresql://postgres@127.0.0.1:5433`.
Set `PGCONNECT_TIMEOUT=5`. Bash uses `export NAME=value`; PowerShell uses `$env:NAME='value'`.
For installed Chrome on Windows, set `AGENTTRUST_BROWSER_PATH` to its executable path;
otherwise Playwright uses its installed Chromium. Browser tests use ports 8700 and 8701.

Keep `AGENTTRUST_RACE_ROUNDS=100` for acceptance. Browser provider traffic is scripted:
these tests do not spend LLM credits or validate a live provider.

## Container smoke test

```bash
docker build -f deploy/agenttrust/Dockerfile.api -t agenttrust-api:ci .
docker compose -p agenttrust-ci -f deploy/agenttrust/smoke.compose.yaml up -d --wait --wait-timeout 120
docker compose -p agenttrust-ci -f deploy/agenttrust/smoke.compose.yaml exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8710/health/ready').read().decode())"
docker compose -p agenttrust-ci -f deploy/agenttrust/smoke.compose.yaml down --volumes
```

This smoke project is disposable and has no published ports or real secrets. It tests a
fresh PostgreSQL 16 database, migrations, a password containing punctuation, the restricted
application role, and readiness against the copied deployment manifest.

## Public release

1. Supply two public DNS names, a Docker-capable host, and the intended BYOK router/model.
2. Set `SITE_HOST`, `PEER_HOST`, `PG_SUPERUSER_PASSWORD`, `PG_APP_PASSWORD` and
   a random persistent `CURSOR_SECRET` in the deployment environment. Never commit secrets.
3. Build for the actual origins:
   `node scripts/build-agents.mjs --site-origin https://SITE_HOST --peer-origin https://PEER_HOST`.
   Replace the host placeholders, then run `npm run build --prefix apps/agenttrust-web`.
4. Run `docker compose -f deploy/agenttrust/compose.yaml up -d --build` on the host.
   The migration job must finish before the API starts. It reads credentials through libpq
   environment variables and quotes the role password as a SQL literal.
5. Check both TLS certificates, the website and peer manifests, partner consent and bridge,
   CSP, `/health/ready`, secure cookies, and that business APIs expose no CORS permission.
6. Run the recovery storyboard with a real provider. Record its router/model, run time,
   request IDs, browser trace (redacted), observed receipts and final synthetic order counts.
7. Record the two-minute video and fill the application/video links in SUBMISSION.md.
   The [source repository](https://github.com/shibaraven/agenttrust-recovery) is already public.

The demo faults are intentionally enabled only for sandbox tenants. Existing data is
preserved by forward migrations. Back up production data before upgrading. Older sandbox
sessions created before migration 003 have no recovery code: while the original session
is active, use **Create recovery code** under **Keep or restore your sandbox**.
Enrollment preserves the tenant, subject and operations. It requires the original
unambiguous sandbox owner with exactly requester/approver roles, CSRF and same-origin
intent; simultaneous enrollment returns one code only. Codes are hashed and never
replaced through this endpoint. Enrollment does not recover an already expired/lost
legacy session. For upgraded clients, `X-AgentTrust-Identity` binds each operation
request to the reviewed identity and rejects a mismatch before side effects.

## Evidence and compatibility

Hosted execution is recorded in [github-ci-20261207](evidence/github-ci-20261207/README.md),
including all 110 test cases, production deployment and TLS verification. Pushes and pull
requests run `.github/workflows/ci.yml`; the manual workflow trigger is also available.
The README badge links to current workflow status.

CI creates `test-results/https` as the runner before it is mounted into Docker.
The verifier needs root only inside its disposable container to install the local test CA;
the runner retains ownership of the host evidence directory. Cleanup steps use EXIT traps
so a log-collection failure cannot prevent container/volume teardown. Both ordinary
deployment and HTTPS cleanup are included in the recorded passing run.

CI stores JUnit, screenshots, Playwright traces, server logs, final synthetic DB state,
latency samples, source hash and version inventory under `test-results/`. Traces may
contain ephemeral test cookies/recovery codes; test databases are deleted. Never record a
real provider key in a public artifact.

Git does not normalize line endings inside `docs/evidence/`; archived byte hashes must
remain identical after publication and cloning on another operating system.

`third_party/agentify-website` remains pinned. The two served runtime copies include
the deterministic action-permission extension in `scripts/runtime-policy.mjs`.
After an intentional contract/dependency/runtime change, regenerate its outputs, review
the diff, then run `node scripts/check-compatibility.mjs --write`. CI uses check mode
and fails on stale files.

Metrics at `/v1/metrics` are authenticated and tenant-scoped. Counters and bounded
P95 samples are per-process and reset on restart; terminal convergence is derived from
durable primary rows. Local latency measurements are not production performance claims.
