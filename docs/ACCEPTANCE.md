# Acceptance status — AgentTrust Recovery (SPEC v1.1 §11, Appendix D)

Status is **PASS** only where a recorded run exists. Everything else stays **NOT_RUN** or
**PARTIAL** with the reason. Evidence files are in `docs/evidence/`.

- Acceptance date: **2026-12-07 (JST)**. Latest evidence: [public deployment preparation / hosted CI](evidence/public-deployment-prep-20261207/README.md). Earlier [local acceptance](evidence/local-release-20261207/README.md) remains the source for Windows lifecycle and local performance results.
- Public source: [shibaraven/agenttrust-recovery](https://github.com/shibaraven/agenttrust-recovery), branch `main`.
- Hosted GitHub Actions: **PASS**, [run #4 / 47769823810](https://github.com/shibaraven/agenttrust-recovery/actions/runs/47769823810), tested commit `ddd821e54328cedf1b17126dd5a91c1092d1dde5`. **137 tests passed**, zero failures/skips; production Compose validation, production-image deployment, both local TLS origins, log collection, cleanup and artifact upload all succeeded. The earlier [110-test run](evidence/github-ci-20261207/README.md) remains archived.
- Hosted environment: Ubuntu 24.04 GitHub runner, Python **3.12.16**, PostgreSQL **16.16**, Node **22.23.5**, Chromium **159.0.8154.6**, Playwright **1.65.3**. Provider responses are scripted; this is not a live LLM or public-domain deployment.
- Local acceptance environment: Ubuntu 24.04 container on Docker Desktop/WSL2, Python **3.12.3**, PostgreSQL **16.16**, Node **22.23.5**; Chromium **159.0.8154.6**, Playwright **1.65.3**. Production API image uses Python 3.13.
- Backend: **64 passed**, 0 failures, 0 skips; real HTTP and PostgreSQL, no database mocks.
- Unit regressions: **24 passed**, 0 failures; runtime dispatch, receipt binding, identity, pagination and unknown-write protection.
- Browser E2E: **20 passed**, 0 failures, 0 skips; scripted LLM, real runtime/API/database and two loopback origins.
- Deployment tooling: **27 passed**, including invalid/same-origin hosts, independent private secrets, overwrite protection, shell precedence, private/wrong DNS addresses, and honest failure reporting. Real Docker Compose interpolation also passed.
- Local two-origin HTTPS: **2 passed**, 0 failures, 0 skips, production Caddy configuration. Total: **137 automated tests passed** (135 Linux pipeline + 2 HTTPS).
- Race rounds: 100 per commit-first / void-first ordering plus 100 unordered races; 10 rounds of 20 simultaneous commits.
- Status latency: 200 measured requests after 10 warmups; **P95 4.67 ms**, median 3.43 ms. Includes HTTP/authentication/primary query; excludes LLM. Local machine only, measured while other verification work was running.
- Clean container deployment: **PASS**, PostgreSQL 16.16, Python 3.13 image, all three migrations, punctuation in app password, restricted role and deployed-manifest readiness. See `local-release-20261207/deployment/ready.json` and `deployment/image-id.txt`.
- Windows lifecycle: **PASS**, actual Chrome 158.0.8127.89, no LLM key. Start → health → confirmed order → Stop → closed ports → Start → identical receipt → Stop. Named demo volume preserved. This is an additional historical lifecycle check, outside the 137 pytest/Node cases.
- Linux CI rehearsal and hosted execution: **PASS**. Both invoke the shared pipeline; hosted CI additionally records its real Git commit, run ID and downloadable evidence.
- Public HTTPS and real LLM: **NOT_RUN**. The submission is **not 100% accepted** until these and the actual video/public links are completed.
- The earlier `recovery-fix-20261207/` Windows run (92 tests) and `docs/evidence/*.xml` remain historical evidence; they are superseded for current acceptance by this Linux/TLS run.

## Requested completion sequence

| Step | Result | Reproduction and evidence |
|---|---|---|
| 1 — Local two-origin HTTPS | PASS | `Verify-AgentTrust.ps1 -Suite Https`; valid chain/hostname, negative untrusted-CA/SNI controls, Secure/HttpOnly/Strict host-only cookies, CSP, public-only CORS, real runtime recovery and peer consent/bridge |
| 2 — Full Linux CI rehearsal | PASS | `Verify-AgentTrust.ps1 -Suite Linux`; shared CI pipeline with 100-round races, real Chromium and PostgreSQL 16; production image/clean migration smoke also recorded |
| 3 — Recovery boundaries and legacy upgrade | PASS | Seven new backend cases, two new unit cases and seven real multi-tab/expiry/legacy browser cases |
| 4 — Windows one-command lifecycle | PASS | `Start-AgentTrust.ps1`, `Get-AgentTrustStatus.ps1`, `Stop-AgentTrust.ps1`; `verify-windows-demo.py` proves identical receipt after restart and closed ports after Stop |

The local TLS CA was installed only inside disposable Linux verification containers.
Windows certificates and hosts were not changed. Both test projects are removed by the
verification script; the local demonstration database is preserved across Stop/Start.

| ID | Result | Evidence (test) | Notes |
|---|---|---|---|
| A01 | PASS | `test_A01_normal_approve_and_commit`, E2E `test_E1_…` | one order, amounts match proposal |
| A02 | PASS | `test_A02_…`, E2E `test_E4_…` | UI shows "Response interrupted"; reload shows the same receipt; one order |
| A03 | PASS | backend `test_A03_…`; browser `test_A03_close_page_before_commit_then_recover_and_void` | actual page close, reopen, original pending operation, explicit termination, zero orders |
| A04 | PASS | `test_A04_…` | no new ID; void converges; late commit rejected |
| A05 | PASS | `test_A05_commit_void_race_…[commit/void]`, `test_A05_unordered_race_invariant` | deterministic lock barrier via `pg_stat_activity`, 100 rounds each |
| A06 | PASS | `test_A06_twenty_concurrent_commits_same_key` | 10 rounds × 20 parallel commits; one receipt; approval not extended |
| A07 | PASS | `test_A07_…` | |
| A08 | PASS | `test_A08_…` | identical 404 for "not yours" and "missing"; `access_denied` audit rows |
| A09 | PASS | `test_A09_…` | controlled fixture (trigger-bypassed delete) |
| A10 | PASS | `test_A10_…` | |
| A11 | PASS | `test_A11_…` | |
| A12 | PASS | `test_A12_…`, E2E `test_E5_…` | timeline shows "Late commit blocked" |
| A13 | PASS | `test_A13_…` | commit tx starts before expiry, gets the lock after; `clock_timestamp()` decides |
| A14 | PASS | `test_A14_…` | DB connections refused → 503 `observation: UNKNOWN`, never NOT_FOUND. No read replica exists in MVP |
| A15 | PASS | `test_A15_…` | backend killed mid-transaction (after order insert) → full rollback |
| A16 | PASS | `test_A16_…` | 503 + persisted `consistency_alert`; no forged rejection |
| A17 | PASS | `test_A17_…`, E2E `test_E3_…` | unknown tool fails closed; no write leaves the browser |
| A18 | PARTIAL | E2E `test_E1_…`, `test_E2_…`, `test_E3_…`, `test_verifier_delegation_…`; `tests/https` | actual two-agent delegation; verifier only receives read tools and forged write is denied. Both loopback HTTP and trusted local HTTPS origins tested. Public HTTPS and real LLM NOT_RUN |
| A19 | PASS | `test_A19_…`, E2E `test_E6_…` | mismatched digest refused in the confirmation callback before the executor |
| A20 | PASS | `test_A20_…` | |
| A21 | PASS | `test_A21_*` (25 cases) | parser 400 / schema 422, zero side effects; FormatChecker proven live |
| A22 | PASS | backend `test_A22_…`, unit paging tests, browser `test_A22_browser_recovers_…` | signed keyset paging; complete traversal; browser sees oldest pending record behind over 100 newer records; incomplete list blocks new proposals |
| A23 | PASS | `test_A23_…`, browser `test_E4_…`, `test_A23_unknown_propose_and_void_…` | propose, void and commit response loss: one write, original ID, visible UNKNOWN and read-only recovery |

## Shared-contract checks (Appendix D)

| ID | Result | Notes |
|---|---|---|
| SH-C01 | PASS | `test_SH_C01_context_branches` (browser side; voice branch only rejected here) |
| SH-C02 | N/A here | voice confirmation events belong to the Voice Ops release |
| SH-C03 | PASS | inside `test_A20_…` |
| SH-C04 | N/A here | voice challenge |
| SH-C05 | PASS | `test_SH_C05_status_code_routing` |
| SH-C06 | PASS | covered by A11/A12/A20 |
| SH-C07 | PASS | covered by A09/A10 |
| SH-C08 | N/A here | voice lock order |
| SH-C09 | PARTIAL | browser rule (new ID only after rejection) tested; voice `proposal_sequence` N/A |
| SH-C10 | PASS | covered by A22 |
| SH-C11 | PARTIAL | AgentTrust fresh-container deployment PASS. Public HTTPS and the separate Voice Ops release remain NOT_RUN |

## Requirement traceability (Appendix D)

| Requirement | Implementation and proof | Status |
|---|---|---|
| AT-CONF-01 | public agent bundles, two runtime agents and second-origin directory; browser A18 | PARTIAL — public HTTPS / live LLM pending |
| AT-REC-01 | adapter recovery index + primary status + bound receipt; A02/A03/A23 | PASS locally |
| AT-VOID-01 | permanent guard, commit/void serialization and immutable receipt; A04–A06/A11–A16 | PASS locally |
| SH-AUTH-01 | cookie/CSRF, tenant+owner scope and runtime verifier permissions; A08/A17 | PASS for AgentTrust |
| SH-OPEN-01 | locked dependencies, generated contracts, public source, hosted CI and clean container start | PARTIAL — source and hosted CI PASS; public application deployment pending |
| VO-CALL-01 / VO-CORR-01 / VO-TKT-01 | separate Voice Ops release | NOT_IMPLEMENTED in this AgentTrust task |

## Priority gaps closed

| Gap | Change | Regression evidence |
|---|---|---|
| Verifier had global write tools | Per-agent allowlists enforced at tool catalog and dispatch, including presentation bindings | Unit forged dispatch + actual browser delegation |
| Session expiry could create another tenant | Private recovery cookie + hashed recovery code restore the same owner; 401 never silently creates another identity | Backend recovery and browser expired-session/cookie-clear tests |
| Old unresolved operations could be omitted | Exhaust signed keyset pages; fail closed for partial lists; remove local 50-ID eviction | 105-operation browser case; failed second-page and 75-ID unit cases |
| New ID while original unresolved | Full-list check before allocation; cross-tab Web Lock; original-ID explicit resend checks | Concurrent proposal and new-proposal gating regressions |
| Receipt mismatch accepted | Verify operation/revision/digest/state and canonical item/quantity/amount/currency before rendering success | Nine corrupt-receipt tests; approval mismatch stops commit |
| New propose UNKNOWN lost the UI ID | Preserve the executor-allocated operation ID in an unknown-outcome event and select it in the workbench | Browser propose-response-loss test |
| Readiness only advertised versions | Check actual primary, migrations, stored contract/registry and deployed manifest | Backend mismatch tests and clean container readiness |
| Contract duplication | JSON Schema generates TypeScript types and strict Pydantic models | Generation check + frontend build + complete backend suite |
| Missing repeatable CI/evidence | Locked dependencies, compatibility check, JUnit, traces, screenshots, final DB state, latency and source/version inventory | `.github/workflows/ci.yml`, `scripts/record-evidence.py` |
| Public Compose required manually built host assets | Build both bundles inside Docker with actual HTTPS origins; persist DB/certificates and wait for healthy API; add private configuration generation, DNS checks and read-only public verification | 27 deployment tests plus real Compose validation in [run #4](evidence/public-deployment-prep-20261207/README.md); actual public deployment remains NOT_RUN |
| Hosted CI could not save HTTPS service logs | Runner creates the evidence bind-mount directory before Docker; EXIT traps guarantee cleanup even when log collection fails | Run #1 failed only at log collection; run #2 passed every workflow step. [Failure and fix](evidence/github-ci-20261207/initial-failure.json) |
| Windows runtime failed to load | Explicit JS MIME for `.js`/`.mjs` in static server | Real Chrome suite on Windows |
| Two first tabs created different identities | A cross-tab session Web Lock serializes metadata/resume/create; storage events invalidate stale sessions | `test_two_first_tabs_share_one_initial_sandbox` |
| Concurrent tabs allocated new proposals | Reviewed identity remains bound through the proposal lock and complete primary-list check | `test_two_real_tabs_confirm_proposals_but_only_one_id_is_sent` |
| Confirmation outlived its identity | Switch closes the original dialog; optional API identity precondition rejects mismatch before any operation write | `test_switch_in_another_tab_closes_the_old_confirmation`, backend identity-precondition case |
| Old response could repaint the new sandbox | Request identity/revision plus UI epoch checks discard delayed reads and committed-write replies | `test_late_read_from_old_identity_cannot_repopulate_the_new_view`, `test_late_committed_response_cannot_appear_in_a_different_sandbox` |
| Expiry between review and write | Refresh identity before send; an expired in-flight write is not replayed automatically | `test_expiry_during_approve_does_not_automatically_resend_the_write` |
| Legacy sandboxes lacked an upgrade path | One-time authenticated recovery-code enrollment keeps tenant, subject and existing operations; refuses role elevation, expired/ambiguous owner and second enrollment | Seven backend identity/enrollment cases and `test_legacy_sandbox_can_enroll_and_restore_its_original_operations` |

`backend-final-state.json` includes deliberately corrupted fixtures from A09/A15/A16; it is
not a claim that every synthetic fixture ends in a normal terminal state. Tests assert the
specified refusal and consistency-alert behavior for those fixtures.

## Remaining release work

Public deployment preparation now includes a self-contained production Compose build,
private configuration generation, DNS-to-server checks and a read-only public HTTPS verifier.
See [the deployment checklist](PUBLIC_DEPLOYMENT_ZH-TW.md). Host/account selection, a budget
and actual DNS names are still required; no VM, paid service or DNS record has been created
by this preparation. The verifier does not count browser recovery or a live LLM as passed.

- Deploy and verify **two public HTTPS origins** and public bundle links. Local two-origin TLS exercises production CSP/CORS and cookies but does not establish public reachability.
- Run the storyboard with a **real LLM provider** and record router/model/time, redacted trace and final receipts. Automated provider responses remain scripted.
- Record the **two-minute participant-narrated video** and add actual public URLs to [SUBMISSION.md](SUBMISSION.md). English submission text and [the storyboard](DEMO_SCRIPT.md) are now drafted.
- Voice Ops directories are reserved scaffolding for a **separate release**; this work does not implement or certify Twilio/DTMF/voice acceptance.
- Legacy pre-003 sandboxes can now enroll a recovery code while their original session is still active. An expired/lost legacy session with no recovery credential remains unrecoverable through this path.

Follow [DEPLOYMENT.md](DEPLOYMENT.md) for reproducible commands, environment settings,
upgrade limits and evidence handling. Build validation still emits upstream advisory
warnings about the omitted optional CRUSE block and custom partner instructions; these
are recorded in the build log, not hidden as passed conformance checks.
