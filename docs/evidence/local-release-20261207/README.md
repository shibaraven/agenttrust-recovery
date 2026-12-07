# Local release acceptance — 2026-12-07 JST

All results below come from completed runs on this machine.

| Check | Result | Evidence |
|---|---|---|
| Linux backend | 64 PASS, zero failures/skips | [JUnit](linux-ci/backend-junit.xml) |
| Node unit regressions | 24 PASS, zero failures/skips | [JUnit](linux-ci/unit-junit.xml) |
| Linux Chromium E2E | 20 PASS, zero failures/skips | [JUnit](linux-ci/e2e-junit.xml) |
| Production-config two-origin local TLS | 2 PASS, zero failures/skips | [JUnit](https/https-junit.xml), [TLS/readiness](https/https-readiness.json), [browser](https/https-browser.json) |
| Clean production API deployment | PASS | [readiness](deployment/ready.json), [image](deployment/image-id.txt), [migration logs](deployment/services.log) |
| Windows Start/Status/Stop and durable receipt | PASS | [result](windows-demo/result.json) |

Total: **110 automated pytest/Node cases**, plus production deployment and Windows
lifecycle checks. Browser provider responses are scripted, except the Windows workflow,
which uses runtime actions without an LLM. Public HTTPS, real-provider execution, hosted
GitHub Actions and the participant video remain **NOT_RUN**.

The [pipeline](linux-ci/pipeline.json) records each actual command stage. The
[environment/evidence manifest](linux-ci/evidence.json) records Python 3.12.3,
Node 22.23.5, PostgreSQL 16.16, Playwright 1.65.3 and source snapshot hash
`df3e2fd73a5fc7b7e83a81d19d94c28afa65530783c8c48b7a5f22cbbaa98d38`.
Chromium was 159.0.8154.6; the native Windows lifecycle used Chrome 158.0.8127.89.
[Latency](linux-ci/status-latency.json): 200 measured requests, P95 4.67 ms, median 3.43 ms.
These are local observations, not a production capacity claim.

The source inventories compare the [Linux image](linux-ci/source-files.json) with the
[final workspace](final-source-files.json). Application, runtime, contracts, tests,
deployment and CI files match. The only later difference is
`scripts/verify-windows-demo.py`: its browser check now expands the collapsed
Decided list before reading the persisted receipt. The Windows PASS is from that corrected
script. `release.json` records this delta and artifact hashes.

Reproduce from PowerShell 7 with Docker Desktop running:

```powershell
.\scripts\Verify-AgentTrust.ps1
.\.venv\Scripts\python.exe scripts/verify-windows-demo.py
```

The second command additionally requires the locked Python test dependencies and installed
Chrome. The independent production deployment commands are in
[DEPLOYMENT.md](../../DEPLOYMENT.md#container-smoke-test) and hosted CI.

HTTPS used Caddy's internal CA, trusted only inside disposable verification containers.
Neither certificate verification nor hostname verification was bypassed. Windows hosts
and certificate stores were not changed.

Traces and screenshots stay in ignored `test-results/`; they can contain ephemeral
test cookies. This archive omits raw session/recovery credentials. Synthetic inconsistent
fixtures in `backend-final-state.json` deliberately test refusal/rollback/alerts;
they are not real user orders. The test databases are removed after verification.
Stop preserves the local demo volume and its synthetic receipt-persistence fixtures.
