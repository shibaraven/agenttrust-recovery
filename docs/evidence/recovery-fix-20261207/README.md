# Recovery fix evidence

Run: AT-20261207-RECOVERY-FIX-01, 2026-12-07 JST.

57 backend + 22 unit + 13 browser tests passed. `evidence.json` records exact versions,
source hash and the hash inventory for the original `test-results/` directory.

This directory retains JUnit, latency, final synthetic DB rows, build checks and clean
PostgreSQL 16 container readiness. The full browser traces, screenshots and console/tool
summaries remain in `test-results/browser/` (ignored by Git); CI uploads them as artifacts.
All provider responses in browser tests are scripted. Real LLM and public HTTPS are not
validated by this run. Browser traces contain only disposable test credentials, and their
test databases were deleted. Controlled corruption fixtures are explained in ACCEPTANCE.md.
