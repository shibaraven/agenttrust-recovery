// Typed bridge to the plain-JS modules under /agents/ (served unchanged, loaded at run time).
// The workbench reads the backend directly, but every write goes through the runtime:
// AgentTrustMount.runAction -> schema validation -> confirmation callback -> executor.

export type BusinessState = "PENDING" | "COMMITTED" | "TERMINAL_REJECTED";

import type { Session } from "./contracts.generated";
export type { Envelope, Receipt, ListItem, Session } from "./contracts.generated";

export interface SavedEntry { operation_id: string; saved_at: string; label: string; item_id: string; quantity: number }

export interface RuntimeReceipt {
  action: string;
  requestId?: string;
  status: "succeeded" | "unknown" | "cancelled" | "not_started";
  result?: Record<string, unknown> & { ok?: boolean; state?: BusinessState; reason?: string; code?: string; operation_id?: string };
  error?: string;
}

export interface CatalogItem { item_id: string; name: string; unit_price_minor: number; currency: string; max_quantity: number }


interface AdapterModule {
  AgentTrustApi: {
    ensureSession(force?: boolean): Promise<Session>;
    newSandbox(): Promise<Session>;
    restoreSession(code: string): Promise<Session>;
    createRecoveryCode(): Promise<Session>;
    listAll(): Promise<{ status: number; body: any; unavailable?: boolean }>;
    read(path: string): Promise<{ status: number; body: any; unavailable?: boolean }>;
    catalog(): Promise<CatalogItem[]>;
    armFault(scenario: string, operationId?: string | null): Promise<{ status: number; body: any }>;
    releaseFaults(): Promise<{ status: number; body: any }>;
  };
  RecoveryIndex: { read(): SavedEntry[] };
  formatMoney(minor: number, currency: string): string;
  validEnvelope(value: unknown): boolean;
}

interface MountModule {
  AssistantMount: { ready: Promise<unknown>; runAction(name: string, args: Record<string, unknown>): Promise<RuntimeReceipt> };
}

const load = <T,>(url: string): Promise<T> => import(/* @vite-ignore */ url) as Promise<T>;

export const adapter = load<AdapterModule>("/agents/agenttrust-adapter.js");
let mount: Promise<MountModule> | null = null;

/** Import site.js once, after the assistant mount point exists in the DOM. */
export function startRuntime(): Promise<MountModule> {
  mount ??= load<MountModule>("/agents/site.js");
  return mount;
}

export async function runAction(name: string, args: Record<string, unknown>): Promise<RuntimeReceipt> {
  const m = await startRuntime();
  return m.AssistantMount.runAction(name, args);
}
