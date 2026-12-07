# Public deployment preparation — hosted acceptance, 2026-12-07 JST

**PASS**: [run #4 / 47769823810](https://github.com/shibaraven/agenttrust-recovery/actions/runs/47769823810),
tested commit [ddd821e54328cedf1b17126dd5a91c1092d1dde5](https://github.com/shibaraven/agenttrust-recovery/commit/ddd821e54328cedf1b17126dd5a91c1092d1dde5).
This is a completed GitHub-hosted Ubuntu 24.04 run.

| Check | Result | Evidence |
|---|---|---|
| Deployment configuration and verifier boundaries | 27 passed | [JUnit](deploy-junit.xml) |
| Backend with PostgreSQL | 64 passed | [JUnit](backend-junit.xml) |
| Node regressions | 24 passed | [JUnit](unit-junit.xml) |
| Chromium E2E | 20 passed | [JUnit](e2e-junit.xml) |
| Local two-origin HTTPS with certificate validation | 2 passed | [JUnit](https/https-junit.xml), [TLS](https/https-readiness.json), [browser](https/https-browser.json) |
| Actual production Compose interpolation | PASS | [Result](production-compose.txt) |
| Production API image and clean migrations | PASS | [Readiness](deployment-ready.json) |
| Log collection, container cleanup, artifact upload | PASS | [Workflow steps](run.json) |

Total: **137 tests**, zero failures/errors/skips. The [summary](summary.json) records suite
counts, source fingerprint and exact hashes of the archived evidence. [Artifact metadata](artifacts.json)
links the downloaded archive to this run. GitHub artifacts expire after 14 days; these selected
JSON/JUnit/text files remain in the repository. Raw browser traces and session data are not
copied into this archive.

The new production configuration builds both static sites with the supplied HTTPS origins
inside Docker, keeps database/API ports private and persists database/certificate volumes.
The CLI generates independent private credentials, refuses overwrites, checks all resolved
A/AAAA addresses against the intended host and prevents shell variables from overriding
validated settings. The unit tests use synthetic hosts/resolver responses; they are not a
public deployment. Actual Compose validation uses temporary credentials which are discarded.

**Public DNS/HTTPS deployment, public browser recovery and a real LLM run remain NOT_RUN.**
No paid cloud resource or DNS record was created. Follow the
[deployment checklist](../../PUBLIC_DEPLOYMENT_ZH-TW.md) after hosting, budget and domains
are supplied. The read-only public verifier reports its own limited scope and never marks
browser recovery or live-provider execution as passed.

The [earlier hosted evidence](../github-ci-20261207/README.md) and
[local Windows/Linux evidence](../local-release-20261207/README.md) remain unchanged.
