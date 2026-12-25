import type { ChatSurface } from "./host";
import { immutableDescriptor, type ExecutionDescriptor } from "./executionPolicy";
import type { ShellExecutionReceipt } from "./shellProcessRegistry";
import { EXECUTOR_CLOCK_DOMAIN, type ExecutionTiming } from "./executionTiming";

export interface ToolExecutionLease {
  token: string;
  expires_at: number;
  result_only?: boolean;
  receipt_identity?: string;
  default_receipt_identity?: string;
  descriptor?: Readonly<ExecutionDescriptor>;
}

export interface ToolExecutionLeaseClaim {
  executorId: string;
  claimId: string;
  deliveryOnly?: boolean;
  turnId: string | number;
  callIds: string[];
  executorContextId?: string;
  receiptLocalPaths?: string;
  policyRevision?: string;
}

export interface ToolDispatchObservation {
  executorId: string;
  observerId: string;
  turnId: string | number;
  callIds: string[];
}

export interface ToolResultPayload {
  tool_call_id: string;
  receipt_scope?: string;
  delivery_proof?: string;
  execution_identity?: string;
  content: string;
  image_data_url?: string;
  shell_execution?: ShellExecutionReceipt;
  execution_timing?: ExecutionTiming;
}

export class ToolResultsDeliveryError extends Error {
  readonly retryable: boolean;
  readonly status?: number;
  readonly reason?: string;

  constructor(message: string, opts: { retryable: boolean; status?: number; reason?: string }) {
    super(message);
    this.name = "ToolResultsDeliveryError";
    this.retryable = opts.retryable;
    this.status = opts.status;
    this.reason = opts.reason;
  }
}

const TOOL_RESULTS_POST_MIN_TIMEOUT_MS = 120_000;
const TOOL_RESULTS_POST_BYTES_PER_MS = 256;
const TOOL_RESULTS_POST_MAX_ATTEMPTS = 5;
const TOOL_RESULTS_POST_RETRY_BASE_DELAY_MS = 1_000;
const TOOL_RESULTS_POST_RETRY_MAX_DELAY_MS = 15_000;

function toolResultsPostTimeoutMs(bodyBytes: number): number {
  return Math.max(TOOL_RESULTS_POST_MIN_TIMEOUT_MS, Math.ceil(bodyBytes / TOOL_RESULTS_POST_BYTES_PER_MS));
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, ms));
}

function toolResultsRetryDelayMs(attempt: number): number {
  const exponential = TOOL_RESULTS_POST_RETRY_BASE_DELAY_MS * (2 ** Math.max(0, attempt - 1));
  const capped = Math.min(TOOL_RESULTS_POST_RETRY_MAX_DELAY_MS, exponential);
  return capped + Math.floor(Math.random() * 250);
}

function isRetryableToolResultsStatus(status: number): boolean {
  return status === 408 || status === 425 || status === 429 || status === 500 || status === 502 || status === 503 || status === 504;
}

/** The turn was stopped, or its session deleted, while the tool ran. */
export function isTurnEndedError(err: unknown): boolean {
  return err instanceof ToolResultsDeliveryError && (err.reason === "no pending tool execution" || err.reason === "session not found");
}

export function isRetryableToolResultsError(err: unknown): boolean {
  if (err instanceof ToolResultsDeliveryError) {
    return err.retryable;
  }
  return true;
}

export function isRetryableToolLeaseClaimError(err: unknown): boolean {
  return err instanceof ToolResultsDeliveryError && err.retryable;
}

function parseJsonObject(text: string): Record<string, unknown> | undefined {
  try {
    const parsed = JSON.parse(text) as unknown;
    if (parsed && typeof parsed === "object") {
      return parsed as Record<string, unknown>;
    }
  } catch {
    return undefined;
  }
  return undefined;
}

function formatToolCallIds(ids: string[]): string {
  const filtered = ids.filter(id => id.length > 0);
  if (filtered.length === 0) {
    return "(none)";
  }
  const shown = filtered.slice(0, 6);
  const suffix = filtered.length > shown.length ? `,+${filtered.length - shown.length} more` : "";
  return `${shown.join(",")}${suffix}`;
}

export interface ToolResultPostDeps {
  fetch: typeof globalThis.fetch;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  updateCookie: (res: Response, webview?: ChatSurface) => void;
  diag: (line: string) => void;
  formatError: (err: unknown) => string;
  onAccepted?: (callIds: string[]) => void;
  onLeaseLost?: (callIds: string[]) => void;
}

async function postToolResultsOnce(
  base: string,
  body: string,
  bodyBytes: number,
  submittedIds: string[],
  deps: ToolResultPostDeps,
  webview?: ChatSurface,
): Promise<{ accepted: string[]; lost: string[]; ignored: string[]; reason: string }> {
  const res = await deps.fetch(`${base}/api/tool-results`, {
    method: "POST",
    redirect: "error",
    headers: { "Content-Type": "application/json", ...deps.requestHeaders(webview) },
    body,
    signal: AbortSignal.timeout(toolResultsPostTimeoutMs(bodyBytes)),
  });
  deps.updateCookie(res, webview);
  const responseText = await res.text().catch(() => "");
  const responseBody = responseText ? parseJsonObject(responseText) : undefined;
  const reason = String(responseBody?.reason || responseBody?.error || "");
  if (res.ok) {
    if (responseBody?.ok === false) {
      const retryable = reason !== "worker_dead" && reason !== "forbidden";
      throw new ToolResultsDeliveryError(
        `/api/tool-results rejected: ${reason || "ok=false"}`,
        { retryable, reason },
      );
    }
    const malformed = () => new ToolResultsDeliveryError("Invalid tool result acknowledgement", { retryable: true });
    if (responseBody?.ok !== true) throw malformed();
    const ids = (key: string): string[] => {
      const value = responseBody[key];
      if (value === undefined) return [];
      if (!Array.isArray(value) || !value.every(id => typeof id === "string")) throw malformed();
      return submittedIds.filter(id => value.includes(id));
    };
    const fresh = ids("accepted_call_ids");
    const accepted = [...new Set([...fresh, ...ids("already_committed_call_ids")])];
    const lost = ids("lost_lease_call_ids"), ignored = ids("ignored_call_ids");
    if ((responseBody.ignored === true && fresh.length > 0)
      || lost.some(id => accepted.includes(id) || ignored.includes(id)) || ignored.some(id => accepted.includes(id))) throw malformed();
    // Older servers did not enumerate stale callbacks. Their ignored reply is never an ACK.
    if (responseBody.ignored === true && !("ignored_call_ids" in responseBody) && reason) {
      const remaining = submittedIds.filter(id => !accepted.includes(id) && !lost.includes(id));
      if (reason === "lease not owned" && !("lost_lease_call_ids" in responseBody)) lost.push(...remaining);
      else ignored.push(...remaining);
    }
    return { accepted, lost, ignored, reason };
  }
  const retryable = isRetryableToolResultsStatus(res.status);
  throw new ToolResultsDeliveryError(
    `/api/tool-results failed: HTTP ${res.status}`,
    { retryable, status: res.status, reason },
  );
}

export function normalizeToolExecutionTurnId(turnId: unknown): number {
  if (typeof turnId === "number" && Number.isSafeInteger(turnId)) {
    return turnId;
  }
  if (typeof turnId === "string" && /^\d+$/.test(turnId.trim())) {
    const parsed = Number(turnId.trim());
    if (Number.isSafeInteger(parsed)) {
      return parsed;
    }
  }
  throw new Error("Remote tool execution requires an integer turn_id");
}

export async function postToolDispatchReceipt(
  base: string,
  sid: string,
  observation: ToolDispatchObservation,
  deps: ToolResultPostDeps,
  webview?: ChatSurface,
  phase: "received" | "preflight_failed" = "received",
): Promise<void> {
  const response = await deps.fetch(`${base}/api/tool-dispatch-receipts`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...deps.requestHeaders(webview) },
    body: JSON.stringify({
      session_id: sid, turn_id: observation.turnId, executor_id: observation.executorId,
      observer_id: observation.observerId, call_ids: observation.callIds, phase,
    }),
    signal: AbortSignal.timeout(15_000),
  });
  deps.updateCookie(response, webview);
  const payload = parseJsonObject(await response.text());
  const accepted = payload?.accepted_call_ids;
  if (!response.ok || payload?.ok !== true || !Array.isArray(accepted)
    || observation.callIds.some(callId => !accepted.includes(callId))) {
    throw new ToolResultsDeliveryError(
      `/api/tool-dispatch-receipts failed: HTTP ${response.status}`,
      { retryable: false, status: response.status },
    );
  }
}

export async function claimToolExecutionLeases(
  base: string,
  sid: string,
  claim: ToolExecutionLeaseClaim,
  deps: ToolResultPostDeps,
  webview?: ChatSurface,
): Promise<Map<string, ToolExecutionLease>> {
  let response: Response;
  try {
    response = await deps.fetch(`${base}/api/tool-execution-leases`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...deps.requestHeaders(webview) },
      body: JSON.stringify({
        session_id: sid,
        executor_id: claim.executorId,
        supports_result_replay: true,
        supports_default_receipts: true,
        claim_id: claim.claimId,
        ...(claim.deliveryOnly ? { delivery_only: true } : {}),
        ...(claim.receiptLocalPaths ? { receipt_local_paths: claim.receiptLocalPaths } : {}),
        turn_id: claim.turnId,
        call_ids: claim.callIds,
        ...(claim.executorContextId ? { executor_context_id: claim.executorContextId, capability: 'tars-execution-v1', policy_revision: claim.policyRevision } : {}),
      }),
      signal: AbortSignal.timeout(15_000),
    });
  } catch (error) {
    throw new ToolResultsDeliveryError(`Execution lease claim could not reach the backend: ${String(error)}`, { retryable: true });
  }
  deps.updateCookie(response, webview);
  const payload = parseJsonObject(await response.text().catch(() => ""));
  if (!response.ok || payload?.ok !== true) {
    throw new ToolResultsDeliveryError(`/api/tool-execution-leases failed: HTTP ${response.status}`, {
      retryable: (response.ok && !payload)
        || (response.status !== 429 && isRetryableToolResultsStatus(response.status)),
      status: response.status,
    });
  }
  const leases = payload.leases;
  if (!leases || typeof leases !== "object") {
    return new Map();
  }
  return new Map(Object.entries(leases).flatMap<[string, ToolExecutionLease]>(([callId, lease]) => {
    if (!lease || typeof lease !== "object") return [];
    const token = (lease as Record<string, unknown>).token;
    const expiresAt = (lease as Record<string, unknown>).expires_at;
    if (typeof token !== "string" || typeof expiresAt !== "number") return [];
    const { descriptor, result_only, receipt_identity, default_receipt_identity } = lease as Record<string, unknown>;
    return [[callId, {
      token, expires_at: expiresAt, result_only: result_only === true,
      ...(typeof receipt_identity === "string" ? { receipt_identity } : {}),
      ...(typeof default_receipt_identity === "string" ? { default_receipt_identity } : {}),
      ...(descriptor ? { descriptor: immutableDescriptor(descriptor) } : {}),
    }]];
  }));
}

export async function renewToolExecutionLeases(
  base: string,
  sid: string,
  claim: Pick<ToolExecutionLeaseClaim, "turnId">,
  leaseTokens: Record<string, string>,
  deps: ToolResultPostDeps,
  webview?: ChatSurface,
): Promise<Map<string, ToolExecutionLease>> {
  const response = await deps.fetch(`${base}/api/tool-execution-leases/renew`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...deps.requestHeaders(webview) },
    body: JSON.stringify({ session_id: sid, turn_id: claim.turnId, lease_tokens: leaseTokens }),
    signal: AbortSignal.timeout(15_000),
  });
  deps.updateCookie(response, webview);
  const payload = parseJsonObject(await response.text().catch(() => ""));
  if (!response.ok || payload?.ok !== true) {
    throw new ToolResultsDeliveryError("/api/tool-execution-leases/renew failed", { retryable: response.status >= 500 });
  }
  const leases = payload.leases;
  if (!leases || typeof leases !== "object") {
    return new Map();
  }
  return new Map(Object.entries(leases).flatMap(([callId, lease]) => {
    if (!lease || typeof lease !== "object") return [];
    const token = (lease as Record<string, unknown>).token;
    const expiresAt = (lease as Record<string, unknown>).expires_at;
    return typeof token === "string" && typeof expiresAt === "number" ? [[callId, { token, expires_at: expiresAt, ...((lease as Record<string, unknown>).descriptor ? { descriptor: immutableDescriptor((lease as Record<string, unknown>).descriptor) } : {}) }]] : [];
  }));
}

export function startToolExecutionLeaseHeartbeat(
  base: string,
  sid: string,
  claim: Pick<ToolExecutionLeaseClaim, "turnId">,
  leaseTokens: Record<string, string>,
  initialLeases: Map<string, ToolExecutionLease>,
  deps: ToolResultPostDeps,
  webview?: ChatSurface,
): () => void {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let leases = new Map(
    Array.from(initialLeases).filter(([callId]) => typeof leaseTokens[callId] === "string"),
  );
  const schedule = (retryAfterMs?: number): void => {
    if (stopped || leases.size === 0) {
      return;
    }
    const nextExpiry = Math.min(...Array.from(leases.values(), lease => lease.expires_at));
    const untilRenewalMs = Math.max(1_000, Math.min(15 * 60_000, Math.floor((nextExpiry * 1_000 - Date.now()) / 3)));
    timer = setTimeout(() => {
      void renew();
    }, retryAfterMs ?? untilRenewalMs);
  };
  const renew = async (): Promise<void> => {
    try {
      const renewed = await renewToolExecutionLeases(base, sid, claim, leaseTokens, deps, webview);
      const renewedByCallId = new Map(
        Array.from(renewed).filter(([callId]) => typeof leaseTokens[callId] === "string"),
      );
      const rejectedCallIds = Object.keys(leaseTokens).filter(callId => !renewedByCallId.has(callId));
      for (const callId of rejectedCallIds) {
        delete leaseTokens[callId];
      }
      if (rejectedCallIds.length > 0) {
        deps.diag(`tool-execution lease renewal rejected sid=${sid} call_ids=${formatToolCallIds(rejectedCallIds)}`);
      }
      // Renew liveness only; neither the command nor its authenticated identity may change.
      for (const [callId, renewedLease] of renewedByCallId) {
        const original = initialLeases.get(callId);
        if (!original || renewedLease.token !== original.token) {
          delete leaseTokens[callId];
          if (original) original.expires_at = 0;
          renewedByCallId.delete(callId);
          continue;
        }
        original.expires_at = renewedLease.expires_at;
      }
      for (const callId of rejectedCallIds) {
        const original = initialLeases.get(callId);
        if (original) original.expires_at = 0;
      }
      leases = renewedByCallId;
      schedule();
    } catch (err) {
      deps.diag(`tool-execution lease renewal failed sid=${sid}: ${deps.formatError(err)}`);
      schedule(5_000);
    }
  };
  schedule();
  return () => {
    stopped = true;
    if (timer) {
      clearTimeout(timer);
    }
  };
}

export async function postToolResults(
  base: string,
  sid: string,
  results: ToolResultPayload[],
  deps: ToolResultPostDeps,
  webview?: ChatSurface,
  leaseTokens: Record<string, string> = {},
  turnId?: number,
): Promise<void> {
  const payload = {
    session_id: sid,
    turn_id: turnId,
    results: results.map(result => ({
      tool_call_id: result.tool_call_id,
      content: result.content,
      ...(result.execution_identity ? { execution_identity: result.execution_identity } : {}),
      ...(result.delivery_proof ? { delivery_proof: result.delivery_proof } : {}),
      ...(result.image_data_url ? { image_data_url: result.image_data_url } : {}),
      ...(result.shell_execution ? { shell_execution: result.shell_execution } : {}),
      ...(result.execution_timing ? { execution_timing: result.execution_timing } : {}),
    })),
    lease_tokens: leaseTokens,
  };
  const callIds = formatToolCallIds(results.map(result => result.tool_call_id));
  const pending = new Set(results.map(result => result.tool_call_id));
  const ignored = new Set<string>();
  for (let attempt = 1; attempt <= TOOL_RESULTS_POST_MAX_ATTEMPTS; attempt++) {
    const sentAt = Date.now() / 1000;
    const body = JSON.stringify({ ...payload, results: payload.results.filter(result => pending.has(result.tool_call_id)).map(result => ({
      ...result, ...(result.execution_timing ? { execution_timing: {
        ...result.execution_timing, callback_sent_at: sentAt, callback_attempt: attempt,
        callback_clock_domain: EXECUTOR_CLOCK_DOMAIN,
      } } : {}),
    })) });
    const bodyBytes = Buffer.byteLength(body, "utf8");
    const startedAt = Date.now();
    deps.diag(`tool-results POST start sid=${sid} attempt=${attempt}/${TOOL_RESULTS_POST_MAX_ATTEMPTS} call_ids=${callIds} bytes=${bodyBytes}`);
    try {
      const ack = await postToolResultsOnce(base, body, bodyBytes, [...pending], deps, webview);
      const { accepted, lost } = ack;
      for (const id of [...accepted, ...lost, ...ack.ignored]) pending.delete(id);
      for (const id of ack.ignored) ignored.add(id);
      if (accepted.length) deps.onAccepted?.(accepted);
      if (lost.length) {
        if (deps.onLeaseLost) deps.onLeaseLost(lost);
        else lost.forEach(id => ignored.add(id));
      }
      if (pending.size) throw new ToolResultsDeliveryError(
        `Missing tool result acknowledgement for ${formatToolCallIds([...pending])}`, { retryable: true });
      if (ignored.size) throw new ToolResultsDeliveryError(
        `Tool results not confirmed for ${formatToolCallIds([...ignored])}`, { retryable: false, reason: ack.reason });
      deps.diag(`tool-results POST response sid=${sid} attempt=${attempt}/${TOOL_RESULTS_POST_MAX_ATTEMPTS} call_ids=${callIds} accepted=${formatToolCallIds(accepted)} duration_ms=${Date.now() - startedAt}`);
      return;
    } catch (err) {
      const retryable = isRetryableToolResultsError(err);
      const willRetry = retryable && attempt < TOOL_RESULTS_POST_MAX_ATTEMPTS;
      deps.diag(
        `tool-results POST failed sid=${sid} attempt=${attempt}/${TOOL_RESULTS_POST_MAX_ATTEMPTS} ` +
        `call_ids=${callIds} duration_ms=${Date.now() - startedAt} retryable=${retryable} will_retry=${willRetry}: ${deps.formatError(err)}`,
      );
      if (!willRetry) {
        throw err;
      }
      await sleep(toolResultsRetryDelayMs(attempt));
    }
  }
}
