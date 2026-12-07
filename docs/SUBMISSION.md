# AgentTrust Recovery — submission draft

**Submission readiness: draft.** Replace the pending links only after the public deployment,
real-provider demonstration and recording have been verified. Do not submit local URLs.

## Elevator pitch

When an agent's checkout is interrupted, did the order happen? AgentTrust Recovery
gives the visitor a verifiable receipt or a definite termination for the original operation.

## Inspiration

A disconnected browser does not tell us whether a server committed an action. Automatically
retrying can duplicate it, while calling it a failure can mislead the person who must decide
what to do next. We wanted the recovery path to be as deliberate as the original approval.

## What it does

Visitors ask a browser agent to price synthetic supplies and save an exact proposal.
Every persistent business action goes through the site's runtime confirmation. The browser
shows the stored item, quantity, amount and destination before the visitor approves.

After a lost response or a closed tab, a read-only receipt verifier queries the original
operation. Pending operations can be terminated explicitly. If completion has already won,
the site returns its original receipt. If termination wins, a late submission cannot create
an order. A recovery code can restore the visitor's original sandbox after cookies are lost.

A second agentic website provides public consumable reference information after the
visitor agrees to contact it. The provider key stays in the caller's browser and is sent
only to the selected LLM router.

## How we built it

React and TypeScript provide the workbench. Two browser agents run on the pinned Cognizant
agentic-web runtime, with a reproducible per-agent action allowlist. FastAPI and PostgreSQL
store immutable proposals, approvals, terminal receipts and an audit timeline. RFC 8785
canonicalization binds the approved action to its digest. Commit and terminate acquire
the same permanent operation guard lock and update the local business record atomically.

JSON Schemas generate TypeScript contracts and strict Python validation models. CI checks
generated bundles and compatibility hashes, runs unit, real-database and browser tests,
and performs a clean container deployment smoke test. Hosted GitHub Actions has passed
137 tests plus production Compose/deployment/local TLS/cleanup checks. Exact commits, executed results and the
initial CI issue and fix are recorded in [ACCEPTANCE.md](ACCEPTANCE.md).

## What we learned

Recovery is a protocol, not just a retry button. We had to distinguish an unknown observation
from a terminal business outcome, preserve the same identity after session expiry, exhaust
every list page, and enforce the verifier's permissions in runtime dispatch.

## Guarantee and limits

The guarantee is at most one local demo order per tenant and operation ID for writers that
follow the shared PostgreSQL locking protocol. Orders are synthetic. This does not claim
distributed exactly-once delivery, real payment rollback, or semantic deduplication across
different operation IDs.

## Required submission links

| Item | Status |
|---|---|
| Public AgentTrust HTTPS website | PENDING — domain/hosting not supplied |
| Public directory HTTPS website | PENDING — separate origin required |
| Public source repository | [shibaraven/agenttrust-recovery](https://github.com/shibaraven/agenttrust-recovery) |
| Hosted CI | PASS — [verified GitHub Actions run](https://github.com/shibaraven/agenttrust-recovery/actions/runs/47769823810) |
| Demo video | PENDING — use [DEMO_SCRIPT.md](DEMO_SCRIPT.md), record the verified deployment |
| Real LLM run | PENDING — provider and authorized BYOK test needed |
