// Mounts the browser runtime (two agents) and owns the confirmation callback.
// SPEC v1.1 §14 "確認與真正寫入的執行鏈": before any irreversible action reaches its
// executor, this callback reads the authoritative canonical proposal with the current
// session, checks operation ID, revision and digest against the reviewed arguments, and
// shows item, quantity, amount, destination and technical details. Only the explicit
// confirm button lets the call through; decline, a read failure or any mismatch stops it.
import { AgentTrustApi, formatMoney, validEnvelope } from "./agenttrust-adapter.js";

const SITE_BASE = new URL("./", import.meta.url).href;

export class AssistantMount {
  static GREETING = "I can price demo supplies, save an order proposal, submit it after you confirm, "
    + "and find out what really happened to an operation after a disconnect.";

  static DIALOGS = {
    operation_propose: {
      title: "Save this order proposal?",
      sentence: "This only saves an immutable proposal on the server. No order is placed yet.",
      confirm: "Save the proposal",
      decline: "Don't save",
    },
    operation_approve_commit: {
      title: "Approve and submit this demo order?",
      sentence: "This approves the exact stored proposal below and submits it as a demo order.",
      confirm: "Approve and submit",
      decline: "Don't submit",
    },
    operation_void: {
      title: "Terminate this operation?",
      sentence: "If the operation already completed, you will see the original result. Otherwise this operation is terminated and a late submit will be blocked.",
      confirm: "Terminate the operation",
      decline: "Keep it as it is",
    },
  };

  static engine = null;
  static #readyResolve;
  static ready = new Promise(resolve => { AssistantMount.#readyResolve = resolve; });

  static async start() {
    const status = document.querySelector("#assistant-status");
    try {
      await AgentTrustApi.ensureSession();
      const { boot } = await import("./runtime/index.js");
      const booted = await boot("#agent-app", {
        originUrl: SITE_BASE,
        sandboxWorkerUrl: new URL("runtime/sandbox-worker.js", SITE_BASE).href,
      });
      AssistantMount.engine = booted.engine;
      AssistantMount.defaultReview = booted.engine.onActionConfirm;
      booted.engine.onActionConfirm = AssistantMount.review;
      AssistantMount.defaultConsent = booted.engine.onConsent;
      booted.engine.onConsent = AssistantMount.consent;
      const engine = booted.engine;
      // Bind confirmation and every phase to the same browser identity.
      const execute = engine.actions.execute.bind(engine.actions);
      engine.actions.execute = async (plan, confirm, invocationId) => {
        const owner = AgentTrustApi.identity(await AgentTrustApi.ensureSession(true));
        const requestIds = plan.map((_, i) => invocationId + ":" + i);
        requestIds.forEach(id => AgentTrustApi.reviewedOwners.set(id, owner));
        try { return await execute(plan, confirm, invocationId); }
        finally { requestIds.forEach(id => AgentTrustApi.reviewedOwners.delete(id)); }
      };
      const needsKey = !engine.mockLLM && !engine.publisherFundedLLM && (!engine.byokKey || engine.byokKey === "demo");
      if (status) {
        status.textContent = needsKey
          ? "Chat needs an AI provider key (AI model settings below). Buttons on this page work without one."
          : "Assistant connected.";
      }
      if (!needsKey) {
        const first = document.querySelector("#ns-msgs .ns-msg.bot");
        if (first) first.textContent = AssistantMount.GREETING;
      }
      AssistantMount.#readyResolve(engine);
      return engine;
    } catch (error) {
      if (status) status.textContent = "The assistant could not load. The recovery panel still reads the backend directly.";
      console.error("Assistant startup failed", error);
      AssistantMount.#readyResolve(null);
      return null;
    }
  }

  /**
   * Run one registered site action through the runtime: schema validation, this page's
   * confirmation callback, then the site-owned executor. The React workbench buttons use
   * this; there is no direct path from a button to approve/commit.
   */
  static async runAction(name, args) {
    const engine = await AssistantMount.ready;
    if (!engine) throw new Error("The runtime is not available; writes are disabled.");
    const ref = `${SITE_BASE.replace(/\/$/, "")}/${encodeURIComponent(engine.top.network.name)}#${name}`;
    const plan = engine.actions.prepare({ kind: "action", action: ref, arguments: args });
    const receipts = await engine.actions.execute(plan, engine.onActionConfirm, crypto.randomUUID());
    return receipts?.[0] || { action: ref, status: "cancelled" };
  }

  static async review(items) {
    const pageOrigin = new URL(document.URL).origin;
    const own = items.filter(i => i.origin === pageOrigin && Object.hasOwn(AssistantMount.DIALOGS, i.action));
    if (own.length && items.length > 1) {
      throw new Error("Nothing ran. Each AgentTrust write needs its own confirmation; run it on its own.");
    }
    if (!own.length) {
      return AssistantMount.defaultReview(items);
    }
    const owner = AgentTrustApi.identity(await AgentTrustApi.ensureSession(true));
    const content = await AssistantMount.dialogContent(items[0]);
    if (content.refusal) {
      // No dialog, no executor: the runtime reports this reason as an error from the tool.
      throw new Error(content.refusal);
    }
    AgentTrustApi.assertIdentity(owner);
    const confirmed = await new Promise(resolve => AssistantMount.openDialog(content, resolve));
    if (!confirmed) return false;
    await AgentTrustApi.ensureSession(true);
    AgentTrustApi.assertIdentity(owner);
    return true;
  }

  /** Build the dialog from authoritative data. Plain data, so tests can check it. */
  static async dialogContent(item) {
    const words = AssistantMount.DIALOGS[item.action];
    const args = item.arguments || {};
    const exact = `${item.action} on ${item.origin} (${item.effect})\n${JSON.stringify(args, null, 2)}`;
    if (item.action === "operation_propose") {
      if (!args.operation_id) {
        const blocked = await AgentTrustApi.proposalBlocker();
        if (blocked) return { refusal: blocked.reason };
      }
      const q = new URLSearchParams({ item_id: args.item_id, quantity: String(args.quantity) });
      const { status, body, unavailable } = await AgentTrustApi.read(`/catalog/preview?${q}`);
      if (unavailable || status !== 200) return { refusal: "Nothing ran: the price could not be read for review." };
      if (!body.ok) return { refusal: `Nothing ran: the site refuses this proposal (${body.reason}).` };
      return { ...words, exact, details: {
        "Item": `${body.name} (${body.item_id})`,
        "Quantity": String(body.quantity),
        "Unit price": formatMoney(body.unit_price_minor, body.currency),
        "Total": formatMoney(body.total_minor, body.currency),
        "What happens": args.operation_id ? `Resend of saved proposal ${args.operation_id}` : "Saves a proposal only — no order",
      } };
    }
    const { status, body, unavailable } = await AgentTrustApi.read(`/operations/${encodeURIComponent(args.operation_id)}`);
    if (unavailable) return { refusal: "Nothing ran: the authoritative proposal could not be read for review." };
    if (status !== 200) return { refusal: "Nothing ran: this operation is not available to this session." };
    if (!validEnvelope(body)) return { refusal: "Nothing ran: the stored result is inconsistent. Query again or contact an administrator." };
    if (body.lookup !== "FOUND" && item.action === "operation_approve_commit") {
      return { refusal: "Nothing ran: the operation record is incomplete, so it cannot be submitted." };
    }
    if (body.operation_id !== args.operation_id || body.proposal_revision !== args.proposal_revision
        || body.action_digest !== args.action_digest) {
      return { refusal: "Nothing ran: the reviewed operation, revision or digest does not match the stored proposal." };
    }
    const p = body.proposal.arguments;
    const details = {
      "Item": p.item_id,
      "Quantity": String(p.quantity),
      "Unit price": formatMoney(p.unit_price_minor, p.currency),
      "Total": formatMoney(p.total_minor, p.currency),
      "Destination": `${body.proposal.action_origin} · ${body.proposal.action}`,
      "Operation ID": body.operation_id,
      "Current state": body.state || "record incomplete (NOT_FOUND)",
    };
    if (item.action === "operation_approve_commit") {
      if (body.state !== "PENDING") {
        return { refusal: `Nothing ran: this operation is already ${body.state}. Read its receipt instead.` };
      }
      if (body.approval_status === "EXPIRED" || body.approval_status === "REVOKED") {
        return { refusal: "Nothing ran: the earlier approval expired. Terminate this operation, then create a new proposal." };
      }
      details["Approval window"] = "300 seconds from approval (server policy browser-order-v1.1)";
    }
    return { ...words, exact: `${exact}\naction_digest (server): ${body.action_digest}`, details };
  }

  static openDialog(content, resolve) {
    const dialog = document.createElement("dialog");
    dialog.className = "assistant-review";
    dialog.setAttribute("aria-labelledby", "assistant-review-title");
    const heading = document.createElement("h2");
    heading.id = "assistant-review-title";
    heading.textContent = content.title;
    heading.tabIndex = -1;
    heading.autofocus = true;
    const sentence = document.createElement("p");
    sentence.textContent = content.sentence;
    dialog.append(heading, sentence);
    const list = document.createElement("dl");
    for (const [label, value] of Object.entries(content.details || {})) {
      const term = document.createElement("dt");
      term.textContent = label;
      const desc = document.createElement("dd");
      desc.textContent = String(value);
      list.append(term, desc);
    }
    const exact = document.createElement("details");
    const exactLabel = document.createElement("summary");
    exactLabel.textContent = "Technical details";
    const exactText = document.createElement("pre");
    exactText.textContent = content.exact;
    exact.append(exactLabel, exactText);
    const buttons = document.createElement("div");
    buttons.className = "assistant-review-buttons";
    const confirmButton = document.createElement("button");
    confirmButton.className = "assistant-confirm";
    confirmButton.textContent = content.confirm;
    confirmButton.addEventListener("click", () => dialog.close("confirm"));
    const declineButton = document.createElement("button");
    declineButton.className = "assistant-decline";
    declineButton.textContent = content.decline;
    declineButton.addEventListener("click", () => dialog.close("decline"));
    buttons.append(declineButton, confirmButton);
    dialog.addEventListener("close", () => {
      globalThis.removeEventListener("agenttrust:identity-reset", identityChanged);
      globalThis.removeEventListener("agenttrust:session", identityChanged);
      dialog.remove();
      resolve(dialog.returnValue === "confirm");
    });
    const identityChanged = () => dialog.close("identity-changed");
    globalThis.addEventListener("agenttrust:identity-reset", identityChanged);
    globalThis.addEventListener("agenttrust:session", identityChanged);
    dialog.append(list, exact, buttons);
    document.body.append(dialog);
    dialog.showModal();
  }

  static async consent(info) {
    const decision = await AssistantMount.defaultConsent(info);
    return decision;
  }
}

globalThis.AgentTrustMount = AssistantMount;
if (typeof document !== "undefined" && document.querySelector?.("#agent-app")) {
  AssistantMount.start();
}
