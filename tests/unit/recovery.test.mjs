import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { AgentTrustApi, RecoveryIndex, SessionRequired, SessionChanged, UnknownOutcome, validEnvelope, envelopeMatches } from "../../apps/agenttrust-web/public/agents/agenttrust-adapter.js";
import { SiteActions } from "../../apps/agenttrust-web/public/agents/site-actions.js";
import { buildToolTable, dispatchToolCall } from "../../apps/agenttrust-web/public/agents/runtime/runner.js";
import { ActionRegistry } from "../../apps/agenttrust-web/public/agents/runtime/actions.js";

const identity = { tenant_id: "sandbox-a", subject_id: "visitor-a", csrf_token: "test-only", roles: ["requester", "approver"] };
function envelope(state = "PENDING", id = crypto.randomUUID()) {
  const arguments_ = { item_id: "FILTER-01", quantity: 2, unit_price_minor: 1500, total_minor: 3000, currency: "JPY" };
  const env = { operation_id: id, proposal_revision: 1, action_digest: "a".repeat(64),
    lookup: "FOUND", state, version: 1, authority: "primary", observed_at: new Date().toISOString(),
    proposal: { arguments: arguments_ }, arguments: arguments_, receipt: null };
  if (state !== "PENDING") env.receipt = { receipt_id: crypto.randomUUID(), operation_id: id,
    proposal_revision: 1, action_digest: env.action_digest, state, decided_at: new Date().toISOString(),
    result: state === "COMMITTED" ? { ...arguments_, order_id: "DEMO-10001" } : { reason: "USER_CANCEL" } };
  return env;
}
beforeEach(() => {
  const values = new Map();
  globalThis.localStorage = { getItem: k => values.get(k) ?? null, setItem: (k, v) => values.set(k, v), removeItem: k => values.delete(k) };
  AgentTrustApi.session = { ...identity };
  AgentTrustApi.revision = 0;
  AgentTrustApi.hadIdentity = false;
  AgentTrustApi.reviewedOwners.clear();
});

test("verifier gets only reads; a forged write dispatch is denied before execution", async t => {
  const manifest = JSON.parse(readFileSync(new URL("../../apps/agenttrust-web/public/agents/agent-manifest.json", import.meta.url)));
  const network = JSON.parse(readFileSync(new URL("../../apps/agenttrust-web/public/agents/agenttrust_recovery.network.json", import.meta.url)));
  const registry = new ActionRegistry();
  t.mock.method(AgentTrustApi, "catalog", async () => [{ item_id: "FILTER-01" }]);
  let executions = 0;
  await SiteActions.registerActions({ register: definition => registry.register(
    { base: "http://127.0.0.1:8700/agents", network: "agenttrust_recovery" },
    definition, () => { executions++; }) });
  const ctx = { manifest, actions: registry, baseOrigin: "http://127.0.0.1:8700/agents", isTop: true,
    activeAgent: "receipt_verifier", confirmWebsiteActions: async () => true,
    network: { name: "agenttrust_recovery", classifyTool: ref => ({ kind: "missing" }) } };
  const verifier = network.tools.find(a => a.name === "receipt_verifier");
  const tools = await buildToolTable(ctx, verifier, [], null);
  assert.deepEqual([...tools.toolByName.keys()].sort(), ["website_operation_list", "website_operation_status"]);
  const write = registry.catalog({ base: ctx.baseOrigin, network: ctx.network.name }).find(a => a.name === "operation_void");
  await assert.rejects(dispatchToolCall(ctx, { kind: "website", ref: write.ref }, {}, null, []), /not callable/);
  assert.equal(executions, 0);
  assert.equal((await buildToolTable(ctx, { name: "unlisted", tools: [] }, [], null)).toolSchemas.length, 0);
  const front = await buildToolTable(ctx, { name: "recovery_front", tools: [] }, [], null);
  assert(front.toolByName.has("website_operation_approve_commit"));
  assert.equal(ctx.activeAgent, "receipt_verifier");
});

for (const state of ["COMMITTED", "TERMINAL_REJECTED"]) {
  test("accepts a bound " + state + " receipt", () => {
    const e = envelope(state);
    assert(envelopeMatches(e, e.operation_id, 1, e.action_digest));
  });
}
for (const [name, corrupt] of [
  ["missing receipt", e => { e.receipt = null; }],
  ["receipt revision", e => { e.receipt.proposal_revision = 2; }],
  ["receipt state", e => { e.receipt.state = "TERMINAL_REJECTED"; }],
  ["receipt ID", e => { e.receipt.receipt_id = "invented"; }],
  ["receipt operation", e => { e.receipt.operation_id = crypto.randomUUID(); }],
  ["receipt digest", e => { e.receipt.action_digest = "b".repeat(64); }],
  ["amount", e => { e.receipt.result.total_minor = 1; }],
  ["currency", e => { e.receipt.result.currency = "USD"; }],
  ["item", e => { e.receipt.result.item_id = "GLOVE-02"; }],
]) test("rejects inconsistent " + name, () => {
  const e = envelope("COMMITTED"); corrupt(e);
  assert.equal(validEnvelope(e), false);
  assert.equal(envelopeMatches(e, e.operation_id, 1, e.action_digest), false);
});

test("all pages are read, including a pending operation older than 100 results", async t => {
  const pending = envelope();
  const recent = Array.from({ length: 100 }, () => envelope("COMMITTED"));
  const paths = [];
  t.mock.method(AgentTrustApi, "read", async path => {
    paths.push(path);
    return { status: 200, body: { items: paths.length === 1 ? recent : [pending],
      next_cursor: paths.length === 1 ? "cursor&encoded" : null } };
  });
  const result = await AgentTrustApi.listAll();
  assert.equal(result.body.items.length, 101);
  assert.equal(result.body.items.at(-1).operation_id, pending.operation_id);
  assert(paths[1].includes("cursor=cursor%26encoded"));
});

test("a failed second page cannot authorize a new proposal", async t => {
  let page = 0;
  t.mock.method(AgentTrustApi, "read", async () => ++page === 1
    ? { status: 200, body: { items: [], next_cursor: "next" } } : { status: 503, unavailable: true });
  const blocker = await AgentTrustApi.proposalBlocker();
  assert.equal(blocker.observation, "UNKNOWN");
});

test("unresolved local IDs are never evicted and cannot cross identities", () => {
  for (let i = 0; i < 75; i++) RecoveryIndex.remember({ operation_id: crypto.randomUUID(), item_id: "FILTER-01", quantity: 2 });
  assert.equal(RecoveryIndex.read().length, 75);
  AgentTrustApi.session = { ...identity, tenant_id: "sandbox-other" };
  assert.deepEqual(RecoveryIndex.read(), []);
  AgentTrustApi.session = identity;
  assert.equal(RecoveryIndex.read().length, 75);
});

test("401 without a recovery cookie requires sign-in and never creates a new tenant", async t => {
  AgentTrustApi.acceptSession(identity);
  AgentTrustApi.session = null;
  const paths = [];
  t.mock.method(globalThis, "fetch", async path => {
    paths.push(path); return new Response("{}", { status: 401 });
  });
  await assert.rejects(AgentTrustApi.ensureSession(true), SessionRequired);
  assert.deepEqual(paths, ["/v1/session", "/v1/session/resume"]);
});

test("a fresh proposal is refused while an earlier one is pending", async t => {
  const pending = envelope();
  t.mock.method(AgentTrustApi, "listAll", async () => ({ status: 200, body: { items: [pending] } }));
  const write = t.mock.method(AgentTrustApi, "write", async () => { throw new Error("must not write"); });
  const r = await SiteActions.propose({ item_id: "FILTER-01", quantity: 2 }, { requestId: "probe" });
  assert.equal(r.code, "UNRESOLVED_OPERATION");
  assert.equal(r.operation_id, pending.operation_id);
  assert.equal(write.mock.callCount(), 0);
  assert.equal(RecoveryIndex.read().length, 0);
});

test("two concurrent new proposals allocate only one ID when the first is unknown", async t => {
  t.mock.method(AgentTrustApi, "listAll", async () => ({ status: 200, body: { items: [] } }));
  const write = t.mock.method(AgentTrustApi, "write", async (phase, id) => { throw new UnknownOutcome(phase, id, "lost"); });
  const outcomes = await Promise.allSettled([1, 2].map(i => SiteActions.propose(
    { item_id: "FILTER-01", quantity: 2 }, { requestId: "parallel-" + i })));
  assert.equal(outcomes[0].status, "rejected");
  assert.equal(outcomes[1].value.code, "UNRESOLVED_OPERATION");
  assert.equal(write.mock.callCount(), 1);
  assert.equal(RecoveryIndex.read().length, 1);
});

test("same-ID resend reads an already committed result without sending any write", async t => {
  const committed = envelope("COMMITTED");
  t.mock.method(AgentTrustApi, "read", async () => ({ status: 200, body: committed }));
  const write = t.mock.method(AgentTrustApi, "write", async () => { throw new Error("must not write"); });
  const r = await SiteActions.propose({ item_id: "FILTER-01", quantity: 2, operation_id: committed.operation_id }, {});
  assert.equal(r.state, "COMMITTED");
  assert.equal(write.mock.callCount(), 0);
});

test("approval binding mismatch stops before commit", async t => {
  const e = envelope();
  const write = t.mock.method(AgentTrustApi, "write", async () => ({ status: 201, body: {
    operation_id: crypto.randomUUID(), proposal_revision: 1, action_digest: e.action_digest, approval_id: crypto.randomUUID(),
  } }));
  await assert.rejects(SiteActions.approveCommit({ operation_id: e.operation_id, proposal_revision: 1,
    action_digest: e.action_digest }, { requestId: "test" }), UnknownOutcome);
  assert.equal(write.mock.callCount(), 1);
});

test("an already aborted runtime invocation cannot send a write", async t => {
  const controller = new AbortController();
  controller.abort();
  let sent = 0;
  t.mock.method(globalThis, "fetch", async (_url, options) => {
    if (options.signal.aborted) throw new DOMException("Aborted", "AbortError");
    sent++;
    return new Response("{}");
  });
  await assert.rejects(AgentTrustApi.write("propose", crypto.randomUUID(),
    "/operations", {}, "cancelled", controller.signal), UnknownOutcome);
  assert.equal(sent, 0);
});

test("a malformed 200 list is unavailable, never a complete empty list", async t => {
  t.mock.method(AgentTrustApi, "read", async () => ({ status: 200, body: {} }));
  const result = await AgentTrustApi.listAll();
  assert.equal(result.status, 503);
  assert.equal(result.unavailable, true);
});

test("a late read response is discarded after the identity changes", async t => {
  let finish;
  t.mock.method(globalThis, "fetch", () => new Promise(resolve => { finish = resolve; }));
  const reading = AgentTrustApi.read("/operations?scope=mine");
  await Promise.resolve();
  AgentTrustApi.acceptSession({ ...identity, tenant_id: "sandbox-new" });
  finish(new Response(JSON.stringify({ items: [envelope()] })));
  await assert.rejects(reading, SessionChanged);
});

test("confirmation for an old identity cannot send a write using a new session", async t => {
  AgentTrustApi.reviewedOwners.set("reviewed", AgentTrustApi.identity());
  t.mock.method(AgentTrustApi, "ensureSession", async () => {
    AgentTrustApi.session = { ...identity, tenant_id: "sandbox-new" };
    return AgentTrustApi.session;
  });
  const fetch = t.mock.method(globalThis, "fetch", async () => { throw new Error("must not send"); });
  await assert.rejects(AgentTrustApi.write("propose", crypto.randomUUID(), "/operations", {}, "reviewed"), SessionChanged);
  assert.equal(fetch.mock.callCount(), 0);
});
