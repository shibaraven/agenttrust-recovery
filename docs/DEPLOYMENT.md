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

See the [Traditional Chinese deployment checklist](PUBLIC_DEPLOYMENT_ZH-TW.md) for
account, billing, DNS and host prerequisites. The two hostnames may share one owned domain
and one Linux host. Public deployment remains NOT_RUN until actual hostnames are supplied.

1. Supply two public DNS names, a Docker Compose host with persistent storage, and a budget
   before provisioning paid resources. Open TCP 80/443; keep PostgreSQL and API ports private.
2. Run `python3 scripts/public_deploy.py init --site ACTUAL_SITE_HOST --peer ACTUAL_PEER_HOST`.
   It creates the ignored `deploy/agenttrust/.env` with independent random credentials,
   owner-only Unix permissions, and refuses overwrites. Save the file for future upgrades.
3. Point both A/AAAA records at the host. Run
   `python3 scripts/public_deploy.py check --dns --expected-ip SERVER_IP`,
   then `python3 scripts/public_deploy.py up --expected-ip SERVER_IP`.
   Repeat `--expected-ip` for every configured IPv4/IPv6 address. All answers must be
   public and match the intended host. Shell variables cannot override the checked settings.
4. Compose builds the API and both static bundles inside Docker using the actual HTTPS
   origins. No host Node/build output is required. Migration completes before API startup;
   Caddy waits for healthy API and persists certificates. The database also restarts with
   Docker and persists data. Neither database nor API publishes a host port.
5. After Caddy obtains certificates, run
   `python3 scripts/public_deploy.py verify --site ACTUAL_SITE_HOST --peer ACTUAL_PEER_HOST`.
   This uses system certificate trust, DNS and read-only HTTP checks; no TLS bypass.
   It records HTTP redirects, HSTS/CSP, readiness, manifests, peer bridge and business API
   isolation in `test-results/public-https/readiness.json`. Failures return nonzero and
   INCOMPLETE. Complete the browser cookie/recovery/consent checks separately on these origins.
6. Run the recovery storyboard with a real provider. Record its router/model, run time,
   request IDs, browser trace (redacted), observed receipts and final synthetic order counts.
7. Record the two-minute video and fill the application/video links in SUBMISSION.md.
   The [source repository](https://github.com/shibaraven/agenttrust-recovery) is already public.

The demo faults are intentionally enabled only for sandbox tenants. Existing data is
preserved by forward migrations. Back up production data and preserve the original secret
file before upgrading; changing PostgreSQL initialization variables does not rotate an
existing volume's superuser password. Never use `down --volumes` on the production project.
Older sandbox
sessions created before migration 003 have no recovery code: while the original session
is active, use **Create recovery code** under **Keep or restore your sandbox**.
Enrollment preserves the tenant, subject and operations. It requires the original
unambiguous sandbox owner with exactly requester/approver roles, CSRF and same-origin
intent; simultaneous enrollment returns one code only. Codes are hashed and never
replaced through this endpoint. Enrollment does not recover an already expired/lost
legacy session. For upgraded clients, `X-AgentTrust-Identity` binds each operation
request to the reviewed identity and rejects a mismatch before side effects.

## Evidence and compatibility

Latest hosted execution is recorded in [public-deployment-prep-20261207](evidence/public-deployment-prep-20261207/README.md),
including all 137 test cases, production Compose validation, clean API deployment and local
TLS verification. The earlier 110-test run remains archived. Pushes and pull
requests run `.github/workflows/ci.yml`; the manual workflow trigger is also available.
The README badge links to current workflow status.

The shared Linux pipeline also tests deployment settings, DNS boundaries, secret handling
and failure reporting under `tests/deploy`. Hosted CI runs
`scripts/check-production-compose.py` against Docker's real interpolation to check
build origins, private DB/API ports, persistent volumes and service startup dependencies.
Its temporary credentials are deleted and are not CI artifacts.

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
