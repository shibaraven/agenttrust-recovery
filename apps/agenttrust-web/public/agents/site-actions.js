// Registers AgentTrust operations with the browser runtime (SPEC v1.1 §14).
// agent-manifest.json loads this module through "actions.module"; the names listed in
// "actions.agentTools" become website_* model tools. Every persistent write is
// "irreversible", so the runtime always asks the visitor before execute() runs:
// in this runtime "write" tools run without a dialog.
//
// Schemas use only the runtime's supported subset (no const/pattern/format:uuid):
// enum:[1] stands in for const, and lengths bound IDs and digests. The backend repeats
// the full validation (strict parser, JSON Schema with FormatChecker, Pydantic strict).
import {
  AgentTrustApi, RecoveryIndex, UnknownOutcome, businessResult, envelopeMatches, validEnvelope,
} from "./agenttrust-adapter.js";

const ID_SCHEMA = {
  type: "string", minLength: 36, maxLength: 36,
  description: "The operation_id exactly as returned by a website_operation_* tool. Never invent one.",
};
const DIGEST_SCHEMA = {
  type: "string", minLength: 64, maxLength: 64,
  description: "action_digest exactly as returned by website_operation_status or website_operation_propose.",
};
const REVISION_SCHEMA = { type: "integer", enum: [1], description: "Always 1 in this version." };

function refusal(body, fallback) {
  const error = body?.error || {};
  return { ok: false, code: error.code || "REFUSED", reason: error.message || fallback };
}

export class SiteActions {
  static async registerActions(actions) {
    let itemIds = ["FILTER-01"];
    try {
      itemIds = (await AgentTrustApi.catalog()).map(i => i.item_id);
    } catch (error) {
      console.error("Catalog unavailable; order tools limited", error);
    }
    const itemSchema = {
      type: "string", enum: itemIds,
      description: "Catalog item_id from website_order_preview or the visitor's choice.",
    };
    const quantitySchema = { type: "integer", minimum: 1, maximum: 100, description: "Units the visitor asked for." };

    actions.register({
      name: "order_preview",
      description: "Read the price and total for an item and quantity from the live demo catalog. "
        + "Creates nothing. Call it before proposing so the visitor sees the exact total.",
      effect: "read",
      inputSchema: {
        type: "object", additionalProperties: false, required: ["item_id", "quantity"],
        properties: { item_id: itemSchema, quantity: quantitySchema },
      },
      execute: SiteActions.preview,
    });

    actions.register({
      name: "operation_list",
      description: "List this visitor's operations, newest first, including unresolved ones (PENDING or never confirmed). "
        + "Combines the authoritative backend list with IDs this browser saved before sending. Use after a reload or "
        + "when the visitor asks what is pending.",
      effect: "read",
      inputSchema: { type: "object", additionalProperties: false, properties: {} },
      execute: SiteActions.list,
    });

    actions.register({
      name: "operation_status",
      description: "Read the authoritative state and receipt of one operation from the primary database. "
        + "lookup NOT_FOUND or an unavailable answer is NOT proof that nothing happened. Only state COMMITTED with a "
        + "receipt means an order exists; TERMINAL_REJECTED means it never will.",
      effect: "read",
      inputSchema: {
        type: "object", additionalProperties: false, required: ["operation_id"],
        properties: { operation_id: ID_SCHEMA },
      },
      execute: SiteActions.status,
    });

    actions.register({
      name: "operation_propose",
      description: "Save an immutable order PROPOSAL (not an order). The server prices it and returns operation_id, "
        + "action_digest and the canonical proposal. Nothing is ordered until website_operation_approve_commit. "
        + "To resend after an unknown result, pass the same operation_id with the same item and quantity.",
      effect: "irreversible",
      timeoutMs: 30000,
      inputSchema: {
        type: "object", additionalProperties: false, required: ["item_id", "quantity"],
        properties: {
          item_id: itemSchema,
          quantity: quantitySchema,
          operation_id: { ...ID_SCHEMA, description: "Only to resend an earlier proposal whose result was unknown." },
        },
      },
      execute: SiteActions.propose,
    });

    actions.register({
      name: "operation_approve_commit",
      description: "Approve and submit one saved proposal as a demo order, after the browser shows the visitor the exact "
        + "stored proposal. Needs operation_id, proposal_revision and action_digest from website_operation_status or "
        + "website_operation_propose in this turn. Returns the business receipt. If the result is unknown, do not retry: "
        + "call website_operation_status.",
      effect: "irreversible",
      timeoutMs: 30000,
      inputSchema: {
        type: "object", additionalProperties: false, required: ["operation_id", "proposal_revision", "action_digest"],
        properties: { operation_id: ID_SCHEMA, proposal_revision: REVISION_SCHEMA, action_digest: DIGEST_SCHEMA },
      },
      execute: SiteActions.approveCommit,
    });

    actions.register({
      name: "operation_void",
      description: "Terminate one operation atomically. If it already completed, this returns the ORIGINAL order "
        + "receipt instead (it never cancels a completed order). Otherwise it records a rejection that blocks any late "
        + "submit. Needs operation_id, proposal_revision and action_digest from website_operation_status.",
      effect: "irreversible",
      timeoutMs: 30000,
      inputSchema: {
        type: "object", additionalProperties: false, required: ["operation_id", "proposal_revision", "action_digest"],
        properties: { operation_id: ID_SCHEMA, proposal_revision: REVISION_SCHEMA, action_digest: DIGEST_SCHEMA },
      },
      execute: SiteActions.void,
    });
  }

  // ---------------------------------------------------------------- reads
  static async preview(args) {
    const q = new URLSearchParams({ item_id: args.item_id, quantity: String(args.quantity) });
    const { status, body, unavailable } = await AgentTrustApi.read(`/catalog/preview?${q}`);
    if (unavailable || status !== 200) return { ok: false, reason: "The catalog could not be read right now." };
    return body;
  }

  static async status(args) {
    const { status, body, unavailable } = await AgentTrustApi.read(`/operations/${encodeURIComponent(args.operation_id)}`);
    if (unavailable) {
      return { ok: false, observation: "UNKNOWN", reason: "The authoritative state could not be read. Try again later or hand it to an administrator. This does not mean the operation failed." };
    }
    if (status === 404) {
      return { ok: false, observation: "NOT_VISIBLE", reason: "No visible operation with this ID for this session. This is not evidence that a write failed." };
    }
    if (status !== 200) return refusal(body, "Status could not be read.");
    return businessResult(body);
  }

  static async list() {
    const { status, body, unavailable } = await AgentTrustApi.listAll();
    if (unavailable || status !== 200) {
      return { ok: false, observation: "UNKNOWN", reason: "The operation list could not be read right now.",
        saved_in_this_browser: RecoveryIndex.read() };
    }
    const known = new Set(body.items.map(i => i.operation_id));
    const savedOnly = RecoveryIndex.read().filter(e => !known.has(e.operation_id));
    return {
      ok: true,
      authority: body.authority,
      observed_at: body.observed_at,
      operations: body.items.map(i => ({
        operation_id: i.operation_id, state: i.state, lookup: i.lookup, created_at: i.created_at,
        proposal_revision: i.proposal_revision, action_digest: i.action_digest, proposal: i.arguments,
        receipt: i.receipt && { receipt_id: i.receipt.receipt_id, state: i.receipt.state, result: i.receipt.result },
      })),
      saved_in_this_browser_without_server_record: savedOnly.map(e => ({
        operation_id: e.operation_id, saved_at: e.saved_at, label: e.label,
        meaning: "Saved before sending; the server has no visible record yet. Resend with the same operation_id or leave it.",
      })),
    };
  }

  // ---------------------------------------------------------------- writes (irreversible)
  static async propose(args, context) {
    const session = await AgentTrustApi.ensureSession();
    const owner = AgentTrustApi.reviewedOwners.get(context.requestId) || AgentTrustApi.identity(session);
    const execute = () => {
      AgentTrustApi.assertIdentity(owner);
      return SiteActions.proposeOnce(args, context);
    };
    // Serialize checks + ID allocation across tabs on this origin, never a database lock.
    if (globalThis.navigator?.locks) {
      return navigator.locks.request("agenttrust-propose:" + session.tenant_id + ":" + session.subject_id, execute);
    }
    const previous = SiteActions.proposalQueue || Promise.resolve();
    const next = previous.catch(() => {}).then(execute);
    SiteActions.proposalQueue = next;
    return next;
  }

  static async proposeOnce(args, context) {
    let operationId = args.operation_id;
    if (operationId) {
      const prior = await AgentTrustApi.read("/operations/" + encodeURIComponent(operationId));
      if (prior.status === 200 && validEnvelope(prior.body)) return businessResult(prior.body);
      if (prior.status !== 404 || prior.unavailable) return {
        ok: false, observation: "UNKNOWN", operation_id: operationId,
        reason: "The original result cannot be verified yet. Nothing was resent.",
      };
      // A resend must reuse the same ID with the same original input (SPEC §5).
      const saved = RecoveryIndex.find(operationId);
      if (!saved || saved.item_id !== args.item_id || saved.quantity !== args.quantity) {
        return { ok: false, code: "RESEND_MISMATCH", reason: "A resend needs an operation_id saved in this browser with the same item and quantity." };
      }
    } else {
      const blocked = await AgentTrustApi.proposalBlocker();
      if (blocked) return blocked;
      operationId = crypto.randomUUID();
      // Saved locally BEFORE the request leaves the browser.
      RecoveryIndex.remember({ operation_id: operationId, label: `${args.quantity} × ${args.item_id}`,
        item_id: args.item_id, quantity: args.quantity });
    }
    const { status, body } = await AgentTrustApi.write("propose", operationId, "/operations", {
      operation_id: operationId,
      proposal_revision: 1,
      action: "create_demo_order",
      arguments: { item_id: args.item_id, quantity: args.quantity },
    }, context.requestId, context.signal);
    RecoveryIndex.notify();
    if (status === 200 || status === 201) {
      return businessResult(body, {
        note: body.state === "PENDING" ? "Proposal saved. Approval and submission are separate confirmed steps."
          : "This operation was already decided. This is the original result.",
      });
    }
    if ([400, 422].includes(status)) RecoveryIndex.forget(operationId);
    return refusal(body, "The proposal was refused; nothing was stored.");
  }

  static async approveCommit(args, context) {
    const { operation_id: id, proposal_revision: revision, action_digest: digest } = args;
    // Phase 1: approve, bound to this runtime invocation's request ID.
    const approve = await AgentTrustApi.write("approve", id, `/operations/${id}/approve`, {
      proposal_revision: revision,
      action_digest: digest,
      context: { kind: "browser_runtime", runtime_request_id: context.requestId },
    }, context.requestId, context.signal);
    if (approve.status === 409 && approve.body?.error?.code === "OPERATION_TERMINAL") {
      const env = approve.body.envelope;
      if (envelopeMatches(env, id, revision, digest)) {
        // Already decided: end with the original receipt; never call commit again.
        RecoveryIndex.notify();
        return businessResult(env, { note: "This operation was already decided. This is its original receipt." });
      }
      throw new UnknownOutcome("approve", id, "terminal envelope did not match the reviewed proposal");
    }
    if (approve.status !== 200 && approve.status !== 201) {
      return refusal(approve.body, "Approval was refused; nothing was ordered.");
    }
    if (approve.body?.operation_id !== id || approve.body.proposal_revision !== revision
        || approve.body.action_digest !== digest || typeof approve.body.approval_id !== "string") {
      throw new UnknownOutcome("approve", id, "Approval binding did not match the reviewed operation.");
    }
    // Phase 2: commit with the server-issued approval ID, same runtime request ID.
    const commit = await AgentTrustApi.write("commit", id, `/operations/${id}/commit`, {
      proposal_revision: revision,
      action_digest: digest,
      approval_id: approve.body.approval_id,
    }, context.requestId, context.signal);
    RecoveryIndex.notify();
    if (commit.status === 200 && envelopeMatches(commit.body, id, revision, digest)) {
      return businessResult(commit.body);
    }
    if (commit.status === 200) {
      throw new UnknownOutcome("commit", id, "receipt did not match the reviewed proposal");
    }
    return refusal(commit.body, "Submit was refused; nothing was ordered.");
  }

  static async void(args, context) {
    const { operation_id: id, proposal_revision: revision, action_digest: digest } = args;
    const { status, body } = await AgentTrustApi.write("void", id, `/operations/${id}/void`, {
      proposal_revision: revision, action_digest: digest, reason: "USER_CANCEL",
    }, context.requestId, context.signal);
    RecoveryIndex.notify();
    if (status === 200 && envelopeMatches(body, id, revision, digest)) {
      return businessResult(body, body.state === "COMMITTED"
        ? { note: "The operation had already completed. The original order stands; nothing was cancelled." }
        : { note: "Terminated. No order exists and a late submit is blocked." });
    }
    if (status === 200) throw new UnknownOutcome("void", id, "receipt did not match the reviewed operation");
    return refusal(body, "Termination was refused.");
  }
}

export const registerActions = SiteActions.registerActions;
