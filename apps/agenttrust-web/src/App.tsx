import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  adapter, runAction, startRuntime,
  type CatalogItem, type Envelope, type ListItem, type RuntimeReceipt, type SavedEntry, type Session,
} from "./runtime";

type Observation = { kind: "unknown" | "refused" | "cancelled" | "info"; text: string; at: string };

const STATE_LABEL: Record<string, string> = {
  COMMITTED: "Completed",
  TERMINAL_REJECTED: "Terminated",
  PENDING: "Pending",
  UNKNOWN: "Result unknown",
  NOT_FOUND: "Record incomplete",
  SAVED: "Not yet on server",
};

const EVENT_LABEL: Record<string, string> = {
  proposed: "Proposal saved",
  propose_replayed: "Proposal resend returned the original",
  approved: "Approved (runtime confirmation)",
  approve_replayed: "Approval resend returned the original",
  committed: "Order committed with receipt",
  commit_replayed: "Late commit returned the original receipt",
  commit_rejected: "Commit rejected",
  late_commit_blocked: "Late commit blocked by the termination record",
  voided: "Terminated by the visitor",
  voided_tombstone: "Termination record written",
  void_replayed_terminal: "Terminate returned the existing result",
  consistency_alert: "Consistency alert",
  fault_armed: "Demo fault armed",
  fault_released: "Demo fault released",
  fault_response_lost_armed: "Demo: committed, response will be dropped",
  commit_stalled: "Demo: submission paused",
  commit_resumed: "Demo: held commit resumed",
};

function stateKey(state: string | null, lookup?: string): string {
  if (lookup === "NOT_FOUND") return "NOT_FOUND";
  return state ?? "UNKNOWN";
}

function Badge({ state }: { state: string }) {
  const icon = state === "COMMITTED" ? "✓" : state === "TERMINAL_REJECTED" ? "■" : state === "PENDING" ? "…" : "?";
  return <span className={`badge badge-${state.toLowerCase()}`}><span aria-hidden="true">{icon}</span> {STATE_LABEL[state] ?? state}</span>;
}

function useMoney() {
  const [fmt, setFmt] = useState<(m: number, c: string) => string>(() => (m: number, c: string) => `${m} ${c}`);
  useEffect(() => { adapter.then(a => setFmt(() => a.formatMoney)); }, []);
  return fmt;
}

// The runtime owns everything inside #agent-app; this component renders once and never again.
const AssistantMountPoint = memo(function AssistantMountPoint() {
  useEffect(() => { startRuntime(); }, []);
  return (
    <section id="assistant" className="assistant panel" aria-labelledby="assistant-heading">
      <h2 id="assistant-heading">Ask the recovery assistant</h2>
      <p className="muted">Two browser agents: <code>recovery_front</code> proposes and submits; <code>receipt_verifier</code> only reads receipts. Every write opens a confirmation showing the stored proposal.</p>
      <p className="assistant-note">Your messages and the data the assistant reads go to the LLM provider you choose in the settings below.</p>
      <p id="assistant-status" role="status">Connecting the assistant…</p>
      <div id="agent-app">
        <div data-ns-slot="header"></div>
        <div className="assistant-panels">
          <div data-ns-slot="chat"></div>
          <div data-ns-slot="agents"></div>
        </div>
        <div data-ns-slot="settings"></div>
      </div>
    </section>
  );
}, () => true);

export function App() {
  const money = useMoney();
  const [session, setSession] = useState<Session | null>(null);
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [items, setItems] = useState<ListItem[]>([]);
  const [saved, setSaved] = useState<SavedEntry[]>([]);
  const [listError, setListError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<Envelope | null>(null);
  const [detailStatus, setDetailStatus] = useState<"ok" | "unavailable" | "not_visible">("ok");
  const [events, setEvents] = useState<{ event: string; at: string; phase: string | null; runtime_request_id: string | null; detail: Record<string, unknown> }[]>([]);
  const [observations, setObservations] = useState<Record<string, Observation>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [itemId, setItemId] = useState("FILTER-01");
  const [quantity, setQuantity] = useState(2);
  const [notice, setNotice] = useState<string | null>(null);
  const [needsSignin, setNeedsSignin] = useState(false);
  const [recoveryCode, setRecoveryCode] = useState("");
  const [showRecoveryCode, setShowRecoveryCode] = useState(false);
  const refreshing = useRef(false);
  const identityEpoch = useRef(0);
  const selectedRef = useRef<string | null>(null);
  selectedRef.current = selected;

  const refresh = useCallback(async () => {
    if (refreshing.current) return;
    refreshing.current = true;
    const epoch = identityEpoch.current;
    try {
    const a = await adapter;
    const list = await a.AgentTrustApi.listAll();
    if (epoch !== identityEpoch.current) return;
    if (list.status === 200) {
      setItems(list.body.items);
      setListError(null);
      const known = new Set<string>(list.body.items.map((i: ListItem) => i.operation_id));
      setSaved(a.RecoveryIndex.read().filter(e => !known.has(e.operation_id)));
    } else {
      setListError("The operation list could not be read from the primary database. Nothing is assumed.");
      setSaved(a.RecoveryIndex.read());
    }
    const id = selectedRef.current;
    if (id) {
      const s = await a.AgentTrustApi.read(`/operations/${id}`);
      if (epoch !== identityEpoch.current || id !== selectedRef.current) return;
      if (s.status === 200 && a.validEnvelope(s.body)) {
        setDetail(s.body);
        setDetailStatus("ok");
        const ev = await a.AgentTrustApi.read(`/operations/${id}/events`);
        if (ev.status === 200 && id === selectedRef.current && epoch === identityEpoch.current) setEvents(ev.body.events);
      } else {
        setDetail(null);
        setEvents([]);
        setDetailStatus(s.unavailable || s.status === 200 ? "unavailable" : "not_visible");
      }
    }
    } catch (error) {
      if (epoch === identityEpoch.current) setListError(error instanceof Error ? error.message : String(error));
    } finally {
      refreshing.current = false;
    }
  }, []);

  useEffect(() => {
    (async () => {
      const a = await adapter;
      setSession(await a.AgentTrustApi.ensureSession());
      setCatalog(await a.AgentTrustApi.catalog());
      await refresh();
    })().catch(err => setNotice(String(err)));
    const onChange = () => { refresh(); };
    const onUnknown = (event: Event) => {
      const id = (event as CustomEvent<{ operation_id: string }>).detail.operation_id;
      if (!id) return;
      setObservations(previous => ({ ...previous, [id]: {
        kind: "unknown", at: new Date().toISOString(),
        text: "The response was interrupted. The original operation may have completed. Query it before doing anything else.",
      } }));
      selectedRef.current = id;
      setSelected(id);
      refresh();
    };
    const onSession = (event: Event) => {
      identityEpoch.current++;
      setSession((event as CustomEvent<Session>).detail);
      setNeedsSignin(false);
      setItems([]); setSaved([]); setSelected(null); setDetail(null); setEvents([]); setObservations({});
      selectedRef.current = null;
    };
    const onSignin = () => {
      identityEpoch.current++;
      setSession(null); setNeedsSignin(true);
      setItems([]); setSaved([]); setSelected(null); setDetail(null); setEvents([]);
      selectedRef.current = null;
    };
    const onIdentityReset = () => {
      identityEpoch.current++;
      setSession(null); setNeedsSignin(false); setListError(null);
      setItems([]); setSaved([]); setSelected(null); setDetail(null); setEvents([]); setObservations({});
      setRecoveryCode(""); selectedRef.current = null;
    };
    window.addEventListener("agenttrust:changed", onChange);
    window.addEventListener("agenttrust:unknown", onUnknown);
    window.addEventListener("agenttrust:session", onSession);
    window.addEventListener("agenttrust:signin", onSignin);
    window.addEventListener("agenttrust:identity-reset", onIdentityReset);
    const timer = window.setInterval(refresh, 4000);
    return () => {
      window.removeEventListener("agenttrust:changed", onChange);
      window.removeEventListener("agenttrust:unknown", onUnknown);
      window.removeEventListener("agenttrust:session", onSession);
      window.removeEventListener("agenttrust:signin", onSignin);
      window.removeEventListener("agenttrust:identity-reset", onIdentityReset);
      window.clearInterval(timer);
    };
  }, [refresh]);

  useEffect(() => { refresh(); }, [selected, refresh]);

  const observe = (id: string | undefined | null, o: Observation) => {
    if (id) setObservations(prev => ({ ...prev, [id]: o }));
  };

  const handle = (receipt: RuntimeReceipt, fallbackId?: string | null) => {
    const r = receipt.result;
    const id = (r?.operation_id as string | undefined) ?? fallbackId ?? null;
    const now = new Date().toISOString();
    if (receipt.status === "unknown") {
      observe(id, { kind: "unknown", at: now, text: "The response was interrupted. The original operation may already have completed. Query it before doing anything else." });
    } else if (receipt.status === "cancelled") {
      setNotice("You declined in the confirmation dialog. Nothing was sent.");
    } else if (r && r.ok === false) {
      observe(id, { kind: "refused", at: now, text: `${r.reason ?? "Refused."}${r.code ? ` (${r.code})` : ""}` });
      if (!id) setNotice(String(r.reason));
    } else if (id) {
      setObservations(prev => { const next = { ...prev }; delete next[id]; return next; });
    }
    if (id) setSelected(id);
    refresh();
  };

  const run = async (label: string, name: string, args: Record<string, unknown>, fallbackId?: string | null) => {
    const epoch = identityEpoch.current;
    setBusy(label);
    setNotice(null);
    try {
      const result = await runAction(name, args);
      if (epoch === identityEpoch.current) handle(result, fallbackId);
    } catch (err) {
      // A thrown confirmation refusal means nothing ran.
      if (epoch === identityEpoch.current) setNotice(`Nothing ran: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(null);
    }
  };

  const propose = () => run("propose", "operation_propose", { item_id: itemId, quantity });
  const resend = (e: SavedEntry) => run("propose", "operation_propose", { item_id: e.item_id, quantity: e.quantity, operation_id: e.operation_id }, e.operation_id);
  const submit = (env: Envelope) => run("submit", "operation_approve_commit",
    { operation_id: env.operation_id, proposal_revision: env.proposal_revision, action_digest: env.action_digest }, env.operation_id);
  const terminate = (env: Envelope) => run("void", "operation_void",
    { operation_id: env.operation_id, proposal_revision: env.proposal_revision, action_digest: env.action_digest }, env.operation_id);

  const fault = async (scenario: string) => {
    const a = await adapter;
    const r = await a.AgentTrustApi.armFault(scenario, selected);
    const label = scenario === "commit_response_lost" ? "the next submit response will be lost" : "the next submission will pause";
    setNotice(r.status === 201 ? `Demo ready: ${label}.` : `Fault not armed (HTTP ${r.status}).`);
    refresh();
  };
  const release = async () => {
    const a = await adapter;
    const r = await a.AgentTrustApi.releaseFaults();
    setNotice(`Released ${r.body?.released ?? 0} held request(s).`);
    window.setTimeout(refresh, 800);
  };
  const newSandbox = async () => {
    if (!window.confirm("Keep your recovery code before switching. A new sandbox has a separate operation history.")) return;
    const a = await adapter;
    setSession(await a.AgentTrustApi.newSandbox());
    setSelected(null);
    setDetail(null);
    setObservations({});
    refresh();
  };
  const restore = async () => {
    setBusy("restore");
    try {
      const a = await adapter;
      await a.AgentTrustApi.restoreSession(recoveryCode);
      setRecoveryCode("");
      window.location.reload();
    } catch (error) { setNotice(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(null); }
  };
  const createRecoveryCode = async () => {
    setBusy("recovery-code");
    try {
      const a = await adapter;
      setSession(await a.AgentTrustApi.createRecoveryCode());
      setNotice("Recovery is enabled for this original sandbox. Save the code now.");
    } catch (error) { setNotice(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(null); }
  };

  const unresolved = items.filter(i => i.state === "PENDING" || i.lookup === "NOT_FOUND");
  const decided = items.filter(i => i.state === "COMMITTED" || i.state === "TERMINAL_REJECTED");
  const selectedItem = useMemo(() => catalog.find(c => c.item_id === itemId), [catalog, itemId]);
  const obs = selected ? observations[selected] : undefined;
  const savedSelected = saved.find(s => s.operation_id === selected);

  return (
    <div className="app">
      <header className="top">
        <div>
          <h1>AgentTrust Recovery</h1>
          <p>Interrupted agent operations get a verifiable result or a definite termination.</p>
        </div>
        <div className="session">
          {session && <span className="muted">Sandbox <code>{session.tenant_id}</code> · {session.roles.join(" + ")}</span>}
          <button className="ghost" onClick={newSandbox}>New sandbox</button>
        </div>
      </header>

      {notice && <div className="notice" role="status">{notice}<button className="link" onClick={() => setNotice(null)} aria-label="Dismiss">×</button></div>}

      <details className="panel recovery-account" open={needsSignin || !!session?.recovery_code || session?.can_create_recovery_code || undefined}>
        <summary>Keep or restore your sandbox</summary>
        <p>Your private recovery code restores the same operations after signing out or clearing cookies. Keep it outside this browser and never send it to the assistant.</p>
        {session?.can_create_recovery_code && <div className="form-row">
          <p>This older sandbox has no recovery code yet. You can keep this identity and its operations.</p>
          <button onClick={createRecoveryCode} disabled={!!busy}>Create recovery code</button>
        </div>}
        {session?.recovery_code && <div className="form-row">
          <label>Recovery code to save
            <input type={showRecoveryCode ? "text" : "password"} value={session.recovery_code} readOnly autoComplete="off" />
          </label>
          <button className="ghost" onClick={() => setShowRecoveryCode(!showRecoveryCode)}>{showRecoveryCode ? "Hide code" : "Show code"}</button>
        </div>}
        {needsSignin && <p role="alert">Your session expired. Restore your original sandbox to find your operations.</p>}
        <div className="form-row">
          <label>Recovery code
            <input type="password" value={recoveryCode} onChange={e => setRecoveryCode(e.target.value)} autoComplete="off" />
          </label>
          <button onClick={restore} disabled={!!busy || recoveryCode.trim().length < 40}>Restore sandbox</button>
        </div>
      </details>

      <main className="grid">
        <div className="col">
          <section className="panel" aria-labelledby="req-heading">
            <h2 id="req-heading">Request &amp; proposal</h2>
            <p className="muted">Synthetic office and warehouse supplies. A proposal is immutable and priced by the server; nothing is ordered until you approve and submit it.</p>
            <div className="form-row">
              <label>Item
                <select value={itemId} onChange={e => setItemId(e.target.value)}>
                  {catalog.map(c => <option key={c.item_id} value={c.item_id}>{c.name} — {money(c.unit_price_minor, c.currency)}</option>)}
                </select>
              </label>
              <label>Quantity
                <input type="number" min={1} max={selectedItem?.max_quantity ?? 100} value={quantity}
                  onChange={e => setQuantity(Math.max(1, Math.min(100, Number(e.target.value) || 1)))} />
              </label>
              <button onClick={propose} disabled={!!busy || !session || !!listError || unresolved.length > 0 || saved.length > 0}>{busy === "propose" ? "Waiting for confirmation…" : "Save proposal"}</button>
            </div>
            {selectedItem && <p className="muted small">Total shown in the confirmation: {money(selectedItem.unit_price_minor * quantity, selectedItem.currency)}</p>}
            {(unresolved.length > 0 || saved.length > 0) && <p className="muted">Resolve the earlier operation before saving another proposal. An unknown result is not a failed order.</p>}
          </section>
          <AssistantMountPoint />
        </div>

        <div className="col">
          <section className="panel" aria-labelledby="ops-heading">
            <h2 id="ops-heading">Operations awaiting a result</h2>
            {listError && <p className="warn">{listError}</p>}
            {unresolved.length === 0 && saved.length === 0 && <p className="muted">Nothing unresolved.</p>}
            <ul className="ops">
              {saved.map(s => (
                <li key={s.operation_id}>
                  <button className={`op ${selected === s.operation_id ? "sel" : ""}`} onClick={() => setSelected(s.operation_id)}>
                    <Badge state="SAVED" /> <span>{s.label}</span> <code>{s.operation_id.slice(0, 8)}</code>
                  </button>
                </li>
              ))}
              {unresolved.map(i => (
                <li key={i.operation_id}>
                  <button className={`op ${selected === i.operation_id ? "sel" : ""}`} onClick={() => setSelected(i.operation_id)}>
                    <Badge state={observations[i.operation_id]?.kind === "unknown" ? "UNKNOWN" : stateKey(i.state, i.lookup)} />
                    <span>{i.arguments.quantity} × {i.arguments.item_id}</span> <code>{i.operation_id.slice(0, 8)}</code>
                  </button>
                </li>
              ))}
            </ul>
            {decided.length > 0 && <details className="decided"><summary>Decided ({decided.length})</summary>
              <ul className="ops">
                {decided.map(i => (
                  <li key={i.operation_id}>
                    <button className={`op ${selected === i.operation_id ? "sel" : ""}`} onClick={() => setSelected(i.operation_id)}>
                      <Badge state={stateKey(i.state)} /> <span>{i.arguments.quantity} × {i.arguments.item_id}</span>
                      {i.receipt?.result.order_id && <code>{i.receipt.result.order_id}</code>}
                    </button>
                  </li>
                ))}
              </ul>
            </details>}
          </section>

          <section className="panel" aria-labelledby="detail-heading">
            <h2 id="detail-heading">Operation</h2>
            {!selected && <p className="muted">Select an operation to see its authoritative state, receipt and timeline.</p>}
            {selected && savedSelected && !detail && (
              <div>
                <p><Badge state="SAVED" /> <code>{selected}</code></p>
                <p>Saved in this browser before sending. Its server result has not been verified. That is not proof the request failed.</p>
                <div className="actions">
                  <button onClick={() => resend(savedSelected)} disabled={!!busy}>Resend the same proposal (same ID)</button>
                  <button className="ghost" onClick={refresh}>Query again</button>
                </div>
              </div>
            )}
            {selected && !detail && !savedSelected && detailStatus === "unavailable" && <p className="warn">The authoritative state could not be read. The result is still unknown; query later or hand it to an administrator.</p>}
            {selected && !detail && !savedSelected && detailStatus === "not_visible" && <p className="muted">Not available to this session.</p>}
            {detail && (
              <div>
                {obs?.kind === "unknown" && (
                  <div className="banner banner-unknown" role="alert">
                    <strong>Response interrupted — the original operation may have completed.</strong>
                    <p>{obs.text}</p>
                    {detail.state && detail.state !== "PENDING" && (
                      <p className="verified">Verified from the primary database at {new Date(detail.observed_at).toLocaleTimeString()}: <Badge state={detail.state} /> This is the original result; nothing was resent.</p>
                    )}
                  </div>
                )}
                {obs?.kind === "refused" && <div className="banner banner-refused" role="status">{obs.text}</div>}
                <div className="detail-head">
                  <Badge state={stateKey(detail.state, detail.lookup)} />
                  <code title="operation_id">{detail.operation_id}</code>
                </div>
                {detail.proposal && (
                  <dl className="kv">
                    <dt>Item</dt><dd>{detail.proposal.arguments.item_id} × {detail.proposal.arguments.quantity}</dd>
                    <dt>Total</dt><dd>{money(detail.proposal.arguments.total_minor, detail.proposal.arguments.currency)}</dd>
                    <dt>Destination</dt><dd>{detail.proposal.action_origin} · {detail.proposal.action}</dd>
                    <dt>Approval</dt><dd>{detail.state === "COMMITTED" ? "Used by the commit" : detail.state === "TERMINAL_REJECTED" ? (detail.approval_status === "NONE" ? "None" : `${detail.approval_status} (no longer usable)`) : `${detail.approval_status}${detail.approval ? ` · expires ${new Date(detail.approval.expires_at).toLocaleTimeString()}` : ""}`}</dd>
                    <dt>Digest</dt><dd><code className="digest">{detail.action_digest}</code></dd>
                    <dt>Observed</dt><dd>{new Date(detail.observed_at).toLocaleTimeString()} · {detail.authority}</dd>
                  </dl>
                )}
                {detail.lookup === "NOT_FOUND" && <p className="warn">The operation record is incomplete. This is not a failure; it can only be terminated.</p>}
                {detail.receipt && (
                  <div className={`receipt receipt-${detail.receipt.state.toLowerCase()}`}>
                    <strong>{detail.receipt.state === "COMMITTED" ? `Order ${detail.receipt.result.order_id}` : `No order · ${detail.receipt.result.reason}`}</strong>
                    <span className="muted small">receipt {detail.receipt.receipt_id.slice(0, 8)}… · {new Date(detail.receipt.decided_at).toLocaleString()}</span>
                  </div>
                )}
                <div className="actions">
                  {detail.state === "PENDING" && detail.approval_status !== "EXPIRED" && detail.approval_status !== "REVOKED" && obs?.kind !== "unknown" &&
                    <button onClick={() => submit(detail)} disabled={!!busy}>{busy === "submit" ? "Working…" : "Approve & submit"}</button>}
                  {(detail.state === "PENDING" || detail.lookup === "NOT_FOUND") &&
                    <button className="danger" onClick={() => terminate(detail)} disabled={!!busy}>{busy === "void" ? "Working…" : "Terminate"}</button>}
                  <button className="ghost" onClick={refresh}>Query again</button>
                  {detail.state === "TERMINAL_REJECTED" && detail.proposal &&
                    <button className="ghost" onClick={() => { setItemId(detail.proposal!.arguments.item_id); setQuantity(detail.proposal!.arguments.quantity); setNotice("Form filled from the terminated operation. Saving creates a new operation ID."); }}>Create a new proposal</button>}
                </div>
                {obs?.kind === "unknown" && detail.state === "PENDING" && <p className="muted small">If it completed, terminating shows the original result instead.</p>}
                <h3>Timeline</h3>
                <ol className="timeline">
                  {events.map((e, n) => (
                    <li key={n} className={`ev ev-${e.event}`}>
                      <span className="t">{new Date(e.at).toLocaleTimeString()}</span>
                      <span>{EVENT_LABEL[e.event] ?? e.event}</span>
                      {e.runtime_request_id && <code className="small" title="runtime request ID">{e.runtime_request_id.slice(0, 13)}…</code>}
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </section>

          {session?.faults_enabled && (
            <section className="panel demo" aria-labelledby="demo-heading">
              <h2 id="demo-heading">Fault injection (isolated sandbox)</h2>
              <p className="muted small">Fixed scenarios only. They apply to the selected operation{selected ? "" : " (or the next one)"}.</p>
              <div className="actions">
                <button className="ghost" onClick={() => fault("commit_response_lost")}>Lose the next commit response</button>
                <button className="ghost" onClick={() => fault("commit_stalled_before_lock")}>Pause the next submission</button>
                <button className="ghost" onClick={release}>Release held commit</button>
              </div>
            </section>
          )}
        </div>
      </main>
      <footer className="foot muted small">
        Open agentic website: <a href="/agents/agent-manifest.json">agent-manifest.json</a> · <a href="/agents/agenttrust_recovery.network.json">network</a> · runtime from cognizant-ai-labs/agentic-web (pinned). Synthetic data only; no payments.
      </footer>
    </div>
  );
}
