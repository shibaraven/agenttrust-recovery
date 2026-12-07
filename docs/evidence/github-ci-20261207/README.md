# Hosted GitHub Actions acceptance — 2026-12-07 JST

**PASS**: [run #2 / 47764532247](https://github.com/shibaraven/agenttrust-recovery/actions/runs/47764532247)
on commit [aff4735ed78c872d1c7bedae1245d58a10a68296](https://github.com/shibaraven/agenttrust-recovery/commit/aff4735ed78c872d1c7bedae1245d58a10a68296).
This is a completed run on a GitHub-hosted Ubuntu 24.04 runner.

| Check | Actual result | Evidence |
|---|---|---|
| Backend against PostgreSQL 16 | 64 passed | [JUnit](backend-junit.xml) |
| Node regressions | 24 passed | [JUnit](unit-junit.xml) |
| Chromium E2E | 20 passed | [JUnit](e2e-junit.xml) |
| Two-origin local HTTPS | 2 passed | [JUnit](https/https-junit.xml), [TLS](https/https-readiness.json), [browser](https/https-browser.json) |
| Production API / clean migrations | PASS | [Readiness](deployment-ready.json) |
| Log collection, container cleanup and artifact upload | PASS | [All workflow steps](run.json) |

Total: **110 tests**, zero failures, errors or skips. [Summary](summary.json) records
the actual source fingerprint and artifact hashes. [Pipeline](pipeline.json) records
individual command results; [environment](evidence.json) records Python 3.12.16,
Node 22.23.5, PostgreSQL 16.16 and Playwright 1.65.3. Chromium was 159.0.8154.6.
The configured commit/void race count remained 100.

The original [run #1](https://github.com/shibaraven/agenttrust-recovery/actions/runs/47763683135)
passed its test suites, but failed saving HTTPS service logs because Docker had created
the host evidence directory as root. That run is **FAIL**, not an accepted result.
[initial-failure.json](initial-failure.json) records the failure and fix commit.
The workflow now creates the directory as the runner before Docker starts and uses
EXIT traps for cleanup. Run #2 proves the fixed workflow, including the previously failed step.

[Artifact metadata](artifacts.json) links the downloaded archive to this exact run and
commit. The GitHub artifact is retained for 14 days; these selected JUnit/JSON files are
permanent repository evidence. Raw traces, screenshots and transient session credentials
remain outside this archive in ignored `test-results/hosted-ci/`.
Git preserves the exact bytes of archived evidence, including its original line endings,
so the recorded SHA-256 hashes can be checked after cloning on Windows or Linux.

Public application DNS/HTTPS, a live LLM-provider run and the participant video are
still **NOT_RUN**. GitHub's local-TLS container test does not establish public reachability.
The earlier [local evidence](../local-release-20261207/README.md) remains historical proof
for the Windows Start/Stop/receipt-persistence workflow.
