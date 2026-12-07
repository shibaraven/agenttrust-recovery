// AgentTrust browser adapter: the only code that talks to the business API.
// SPEC v1.1 §9, §14. Writes are reached only through runtime-registered actions
// (site-actions.js); this module never decides that an order exists: only a backend
// receipt with state COMMITTED does.

const API = "/v1";
const INDEX_KEY = "agenttrust.recovery.v2";
const IDENTITY_KEY = "agenttrust.identity.v1";
const WRITE_TIMEOUT_MS = 15000;
const READ_TIMEOUT_MS = 5000;
const READ_RETRY_DELAYS_MS = [500, 1000, 2000];

export class SessionRequired extends Error {
  constructor() {
    super("Restore your original sandbox with its recovery code. No new identity was created.");
    this.name = "SessionRequired";
  }
}

export class SessionChanged extends Error {
  constructor() {
    super("The sandbox changed while this request was running. Query the current sandbox again.");
    this.name = "SessionChanged";
  }
}

/** Thrown when a write may or may not have happened. The runtime reports it as "unknown". */
export class UnknownOutcome extends Error {
  constructor(phase, operationId, detail, owner = AgentTrustApi.identity()) {
    super(`Outcome unknown during ${phase} for operation ${operationId}. ` +
      "It may already have completed. Query operation_status before doing anything else; do not resend.");
    this.name = "UnknownOutcome";
    this.phase = phase;
    this.operationId = operationId;
    this.detail = detail;
    // Runtime error receipts may omit executor-allocated IDs. Preserve the UI link
    // independently, especially when the very first propose response is lost.
    if (owner === AgentTrustApi.identity()) {
      globalThis.dispatchEvent?.(new CustomEvent("agenttrust:unknown", {
        detail: { operation_id: operationId, phase },
      }));
    }
  }
}

/**
 * Browser-local recovery index: operation ID, time and a display label only.
 * No credentials. Clearing it never deletes backend records; after sign-in the backend
 * list is the authority (SPEC §9).
 */
export class RecoveryIndex {
  static key() {
    const s = AgentTrustApi.session;
    return s ? INDEX_KEY + ":" + s.tenant_id + ":" + s.subject_id : null;
  }

  static read() {
    try {
      const key = RecoveryIndex.key();
      const raw = key && globalThis.localStorage?.getItem(key);
      const list = raw ? JSON.parse(raw) : [];
      return Array.isArray(list) ? list.filter(e => typeof e?.operation_id === "string") : [];
    } catch {
      return [];
    }
  }

  static remember(entry) {
    const list = RecoveryIndex.read().filter(e => e.operation_id !== entry.operation_id);
    list.unshift({
      operation_id: entry.operation_id,
      saved_at: new Date().toISOString(),
      label: String(entry.label || "").slice(0, 80),
      item_id: entry.item_id,
      quantity: entry.quantity,
    });
    const key = RecoveryIndex.key();
    if (!key || !globalThis.localStorage) throw new Error("Recovery storage is unavailable; nothing was sent.");
    globalThis.localStorage.setItem(key, JSON.stringify(list));
    RecoveryIndex.notify();
  }

  static forget(operationId) {
    const key = RecoveryIndex.key();
    if (key) globalThis.localStorage?.setItem(key,
      JSON.stringify(RecoveryIndex.read().filter(e => e.operation_id !== operationId)));
  }

  static hasIdentity() {
    return !!globalThis.localStorage?.getItem(IDENTITY_KEY)
      || !!globalThis.localStorage?.getItem("agenttrust.recovery.v1");
  }

  static find(operationId) {
    return RecoveryIndex.read().find(e => e.operation_id === operationId) || null;
  }

  static notify() {
    globalThis.dispatchEvent?.(new CustomEvent("agenttrust:changed"));
  }
}

export class AgentTrustApi {
  static session = null;
  static revision = 0;
  static hadIdentity = false;
  static reviewedOwners = new Map();
  static identity(session = AgentTrustApi.session) {
    return session ? session.tenant_id + ":" + session.subject_id : null;
  }
  static invalidate() {
    AgentTrustApi.session = null;
    AgentTrustApi.revision++;
    globalThis.dispatchEvent?.(new CustomEvent("agenttrust:identity-reset"));
  }
  static sessionLock(fn) {
    return globalThis.navigator?.locks ? navigator.locks.request("agenttrust-session", fn) : fn();
  }
  static assertIdentity(owner, revision = AgentTrustApi.revision) {
    if (owner !== AgentTrustApi.identity() || revision !== AgentTrustApi.revision) throw new SessionChanged();
  }

  /** Current session, or a fresh isolated sandbox session for this visitor. */
  static #pending = null;

  static acceptSession(session) {
    const previous = AgentTrustApi.session;
    AgentTrustApi.session = session;
    AgentTrustApi.hadIdentity = true;
    globalThis.localStorage?.setItem(IDENTITY_KEY, JSON.stringify({
      tenant_id: session.tenant_id, subject_id: session.subject_id,
    }));
    if (!previous || previous.tenant_id !== session.tenant_id || previous.subject_id !== session.subject_id) {
      AgentTrustApi.revision++;
      globalThis.dispatchEvent?.(new CustomEvent("agenttrust:session", { detail: session }));
    }
    return session;
  }

  static async sessionPost(path, body = {}) {
    return fetch(API + "/session/" + path, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "content-type": "application/json", "x-agenttrust-session": "1" },
      body: JSON.stringify(body),
    });
  }

  static ensureSession(force = false) {
    const marker = globalThis.localStorage?.getItem(IDENTITY_KEY);
    if (AgentTrustApi.session && marker) {
      try {
        if (AgentTrustApi.identity(JSON.parse(marker)) !== AgentTrustApi.identity()) AgentTrustApi.invalidate();
      } catch { AgentTrustApi.invalidate(); }
    }
    if (AgentTrustApi.session && !force) return Promise.resolve(AgentTrustApi.session);
    // One in-flight request for all callers: two concurrent first loads must not create two
    // sandbox sessions (the cookie would belong to one, the cached CSRF token to the other).
    AgentTrustApi.#pending ??= AgentTrustApi.sessionLock(async () => {
      try {
        let res = await fetch(`${API}/session`, { credentials: "same-origin", cache: "no-store" });
        if (res.status === 401) {
          res = await AgentTrustApi.sessionPost("resume");
          if (res.status === 401) {
            if (AgentTrustApi.hadIdentity || AgentTrustApi.session || RecoveryIndex.hasIdentity()) {
              AgentTrustApi.session = null;
              globalThis.dispatchEvent?.(new CustomEvent("agenttrust:signin"));
              throw new SessionRequired();
            }
            res = await AgentTrustApi.sessionPost("demo");
          }
        }
        if (!res.ok) throw new Error(`Session unavailable (HTTP ${res.status}).`);
        return AgentTrustApi.acceptSession(await res.json());
      } finally {
        AgentTrustApi.#pending = null;
      }
    });
    return AgentTrustApi.#pending;
  }

  static async newSandbox() {
    return AgentTrustApi.sessionLock(async () => {
    const res = await AgentTrustApi.sessionPost("demo");
    if (!res.ok) throw new Error(`Session unavailable (HTTP ${res.status}).`);
    AgentTrustApi.acceptSession(await res.json());
    RecoveryIndex.notify();
    return AgentTrustApi.session;
    });
  }

  static async restoreSession(code) {
    return AgentTrustApi.sessionLock(async () => {
    const res = await AgentTrustApi.sessionPost("restore", { recovery_code: code.trim() });
    if (!res.ok) throw new SessionRequired();
    AgentTrustApi.acceptSession(await res.json());
    RecoveryIndex.notify();
    return AgentTrustApi.session;
    });
  }

  static async createRecoveryCode() {
    const session = await AgentTrustApi.ensureSession(true);
    // Keep its recovery cookie and identity switch in the same cross-tab lock.
    return AgentTrustApi.sessionLock(async () => {
    AgentTrustApi.assertIdentity(AgentTrustApi.identity(session));
    const res = await fetch(API + "/session/recovery-code", {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "content-type": "application/json", "x-agenttrust-session": "1",
        "x-csrf-token": session.csrf_token, "x-agenttrust-identity": AgentTrustApi.identity(session) },
      body: "{}",
    });
    const body = await res.json();
    if (!res.ok) throw new Error(body?.error?.message || "Recovery code could not be created.");
    AgentTrustApi.assertIdentity(AgentTrustApi.identity(session));
    return AgentTrustApi.acceptSession({ ...session, can_create_recovery_code: false, recovery_code: body.recovery_code });
    });
  }

  /** Read-only GET with the bounded 0.5 / 1 / 2 s retry. Never used for writes. */
  static async read(path) {
    const owner = AgentTrustApi.identity(await AgentTrustApi.ensureSession());
    const revision = AgentTrustApi.revision;
    let last = null;
    for (let attempt = 0; attempt <= READ_RETRY_DELAYS_MS.length; attempt++) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), READ_TIMEOUT_MS);
      try {
        const res = await fetch(`${API}${path}`, {
          credentials: "same-origin", cache: "no-store", signal: controller.signal,
          headers: { "x-agenttrust-identity": owner },
        });
        const body = await AgentTrustApi.json(res);
        AgentTrustApi.assertIdentity(owner, revision);
        if (body?.error?.code === "SESSION_IDENTITY_CHANGED") {
          AgentTrustApi.invalidate();
          await AgentTrustApi.ensureSession(true);
          throw new SessionChanged();
        }
        if (res.status === 401) {
          await AgentTrustApi.ensureSession(true);
          continue;
        }
        if (res.status < 500) return { status: res.status, body };
        last = { status: res.status, body };
      } catch (error) {
        if (error instanceof SessionRequired || error instanceof SessionChanged) throw error;
        last = { status: 0, body: null, error: String(error?.message || error) };
      } finally {
        clearTimeout(timer);
      }
      if (attempt < READ_RETRY_DELAYS_MS.length) {
        await new Promise(r => setTimeout(r, READ_RETRY_DELAYS_MS[attempt]));
      }
    }
    return { status: last?.status || 0, body: last?.body || null, unavailable: true };
  }

  /** Exhaust every page; a partial list cannot establish that nothing is pending. */
  static async listAll() {
    const session = await AgentTrustApi.ensureSession();
    const identity = session.tenant_id + ":" + session.subject_id;
    const items = new Map(), cursors = new Set();
    let cursor = null, observed_at = null;
    for (let page = 0; page < 200; page++) {
      const result = await AgentTrustApi.read("/operations?scope=mine&limit=100" +
        (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""));
      const now = AgentTrustApi.session;
      if (!now || identity !== now.tenant_id + ":" + now.subject_id) throw new SessionRequired();
      if (result.status !== 200 || result.unavailable || !Array.isArray(result.body?.items)) return {
        status: result.status === 200 ? 503 : result.status, unavailable: true, body: null,
      };
      for (const item of result.body.items) {
        if (!validEnvelope(item)) return { status: 503, unavailable: true, body: null };
        items.set(item.operation_id, item);
        if (item.state === "COMMITTED" || item.state === "TERMINAL_REJECTED") RecoveryIndex.forget(item.operation_id);
      }
      observed_at = result.body.observed_at;
      cursor = result.body.next_cursor;
      if (!cursor) return { status: 200, body: { items: [...items.values()], authority: "primary", observed_at } };
      if (typeof cursor !== "string" || cursors.has(cursor)) break;
      cursors.add(cursor);
    }
    return { status: 503, unavailable: true, body: null };
  }

  static async proposalBlocker() {
    const result = await AgentTrustApi.listAll();
    if (result.unavailable) return { ok: false, observation: "UNKNOWN",
      reason: "Read all earlier operations before saving another proposal. Try querying again." };
    const pending = result.body.items.find(e => e.state === "PENDING" || e.lookup === "NOT_FOUND");
    if (pending) return { ok: false, code: "UNRESOLVED_OPERATION", operation_id: pending.operation_id,
      reason: "Resolve or terminate the earlier operation before saving another proposal." };
    const known = new Set(result.body.items.map(e => e.operation_id));
    const local = RecoveryIndex.read().find(e => !known.has(e.operation_id));
    if (local) return { ok: false, code: "UNRESOLVED_OPERATION", operation_id: local.operation_id,
      reason: "An earlier proposal has an unknown result. Query or explicitly resend that same ID." };
    return null;
  }

  /**
   * One write request. Returns {status, body} for any answer the backend gave with a
   * business meaning (2xx, 4xx). Throws UnknownOutcome for network errors, timeouts and
   * every 5xx: the write may have happened, so the caller must query, never resend.
   */
  static async write(phase, operationId, path, body, requestId, signal) {
    const owner = AgentTrustApi.reviewedOwners.get(requestId) || AgentTrustApi.identity();
    if (signal?.aborted) throw new UnknownOutcome(phase, operationId, "Aborted before send", owner);
    const session = await AgentTrustApi.ensureSession(true);
    if (owner) AgentTrustApi.assertIdentity(owner);
    const revision = AgentTrustApi.revision;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), WRITE_TIMEOUT_MS);
    const abort = () => controller.abort();
    signal?.addEventListener?.("abort", abort);
    if (signal?.aborted) controller.abort();
    let res, parsed;
    try {
      res = await fetch(`${API}${path}`, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        signal: controller.signal,
        headers: {
          "content-type": "application/json",
          "x-csrf-token": session.csrf_token,
          "x-runtime-request-id": requestId,
          "x-agenttrust-identity": AgentTrustApi.identity(session),
        },
        body: JSON.stringify(body),
      });
      parsed = await AgentTrustApi.json(res);
      AgentTrustApi.assertIdentity(AgentTrustApi.identity(session), revision);
    } catch (error) {
      if (error instanceof SessionChanged) throw error;
      throw new UnknownOutcome(phase, operationId, String(error?.message || error), owner);
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener?.("abort", abort);
    }
    if (res.status >= 500) {
      throw new UnknownOutcome(phase, operationId, `HTTP ${res.status}`, owner);
    }
    if (parsed === undefined) {
      throw new UnknownOutcome(phase, operationId, `HTTP ${res.status} without a readable body`, owner);
    }
    return { status: res.status, body: parsed };
  }

  static async json(res) {
    try {
      return await res.json();
    } catch {
      return undefined;
    }
  }

  static async catalog() {
    const res = await fetch(`${API}/catalog`, { cache: "no-store" });
    if (!res.ok) throw new Error("Catalog unavailable.");
    return (await res.json()).items;
  }

  static async armFault(scenarioId, operationId = null) {
    const session = await AgentTrustApi.ensureSession();
    const res = await fetch(`${API}/demo/faults`, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "content-type": "application/json", "x-csrf-token": session.csrf_token },
      body: JSON.stringify(operationId ? { scenario_id: scenarioId, operation_id: operationId } : { scenario_id: scenarioId }),
    });
    return { status: res.status, body: await AgentTrustApi.json(res) };
  }

  static async releaseFaults() {
    const session = await AgentTrustApi.ensureSession();
    const res = await fetch(`${API}/demo/faults/release`, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "content-type": "application/json", "x-csrf-token": session.csrf_token },
      body: "{}",
    });
    return { status: res.status, body: await AgentTrustApi.json(res) };
  }
}

globalThis.addEventListener?.("storage", event => {
  if (event.key !== IDENTITY_KEY && event.key !== null) return;
  AgentTrustApi.invalidate();
  void AgentTrustApi.ensureSession(true).then(() => RecoveryIndex.notify()).catch(() => {});
});

/** Format integer minor units for display. JPY has no fractional unit. */
export function formatMoney(minor, currency) {
  const digits = currency === "JPY" ? 0 : 2;
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency, minimumFractionDigits: digits })
      .format(digits ? minor / 100 : minor);
  } catch {
    return `${minor} ${currency}`;
  }
}

/** True when a terminal envelope from the backend matches the operation the visitor reviewed. */
export function envelopeMatches(envelope, operationId, revision, digest) {
  return validEnvelope(envelope) && ["COMMITTED", "TERMINAL_REJECTED"].includes(envelope.state)
    && envelope.operation_id === operationId && envelope.proposal_revision === revision
    && envelope.action_digest === digest;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export function validEnvelope(env) {
  if (!env || !UUID.test(env.operation_id) || env.proposal_revision !== 1
      || !/^[0-9a-f]{64}$/.test(env.action_digest)) return false;
  if (env.lookup === "NOT_FOUND") return env.state === null && env.receipt === null;
  if (env.lookup !== "FOUND") return false;
  if (env.state === "PENDING") return env.receipt === null;
  if (!["COMMITTED", "TERMINAL_REJECTED"].includes(env.state)) return false;
  const r = env.receipt;
  if (!r || !UUID.test(r.receipt_id) || r.operation_id !== env.operation_id
      || r.proposal_revision !== env.proposal_revision || r.action_digest !== env.action_digest
      || r.state !== env.state || !Number.isFinite(Date.parse(r.decided_at))) return false;
  if (env.state === "TERMINAL_REJECTED") return typeof r.result?.reason === "string"
    && !!r.result.reason && r.result.order_id === undefined;
  const a = env.proposal?.arguments || env.arguments;
  return !!a && typeof r.result?.order_id === "string" && !!r.result.order_id
    && Number.isSafeInteger(r.result.total_minor) && r.result.total_minor > 0
    && r.result.total_minor === a.total_minor && r.result.currency === a.currency
    && r.result.item_id === a.item_id && r.result.quantity === a.quantity;
}

/** Summary the model and the UI both read: business state is separate from handler status. */
export function businessResult(envelope, extra = {}) {
  if (!validEnvelope(envelope)) throw new UnknownOutcome("verify", envelope?.operation_id,
    "The backend envelope or receipt was inconsistent.");
  const receipt = envelope?.receipt || null;
  return {
    ok: true,
    operation_id: envelope.operation_id,
    lookup: envelope.lookup,
    state: envelope.state,
    proposal_revision: envelope.proposal_revision,
    action_digest: envelope.action_digest,
    approval_status: envelope.approval_status ?? null,
    proposal: envelope.proposal?.arguments ?? null,
    receipt: receipt && {
      receipt_id: receipt.receipt_id,
      state: receipt.state,
      result: receipt.result,
      decided_at: receipt.decided_at,
    },
    observed_at: envelope.observed_at,
    authority: envelope.authority,
    ...extra,
  };
}
