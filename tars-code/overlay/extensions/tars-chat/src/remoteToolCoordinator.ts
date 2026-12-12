import { descriptorIdentity, executionDigest, startupExecutionPolicy, validateExecutionAuthorization, type ExecutionAuthorization } from './executionPolicy';
import type { ReceiptMapping } from './executorContext';
import type { ShellExecutionReceipt } from './shellProcessRegistry';
import {
  executionDeadlineMsForBatch,
  executionTimeoutMsForCall,
  observeExecutionDeadline,
  readOnlyObservationDeadlineMs,
  type RemoteToolCall,
  type RemoteToolExecutionProgress,
} from "./remoteToolExecutionWatchdog";

export type { RemoteToolCall } from "./remoteToolExecutionWatchdog";
export { RemoteToolExecutionDeadlineError, isRemoteToolExecutionDeadlineError } from "./remoteToolExecutionWatchdog";

export interface RemoteToolResult {
  tool_call_id: string;
  content: string;
  execution_identity?: string;
  receipt_scope?: string;
  delivery_proof?: string;
  shell_execution?: ShellExecutionReceipt;
}

interface RemoteToolExecutionMetadata { sessionId: string; authorizations?: ReadonlyMap<string, ExecutionAuthorization>; }
type ExecuteToolBatch = (batch: RemoteToolCall[], workspaceDir: string, metadata?: RemoteToolExecutionMetadata) => Promise<RemoteToolResult[]>;
type DeliverToolResults = (results: RemoteToolResult[]) => Promise<void>;

interface InFlightRemoteToolCall {
  promise: Promise<RemoteToolResult>;
  deadlineMs: number;
  startedAtMs: number;
  call: RemoteToolCall;
}

interface SessionToolState {
  inFlightByCallId: Map<string, InFlightRemoteToolCall>;
  completedByCallId: Map<string, RemoteToolResult>;
  timedOutByCallId: Set<string>;
  deliveryInFlightByKey: Map<string, Promise<void>>;
}

export interface PersistentRemoteToolResultStore {
  load(sessionId: string, turnId: string | number | undefined, callId: string): Promise<RemoteToolResult | undefined>;
  save(sessionId: string, turnId: string | number | undefined, results: RemoteToolResult[]): Promise<void>;
  accept?(sessionId: string, callId: string, executionIdentity: string): Promise<boolean>;
}

export class RemoteToolExecutionUnconfirmedError extends Error {
  constructor(callId: string) { super(`Operation ${callId} was already accepted; outcome remains unconfirmed, not failed; do not replay`); }
}

const MAX_COMPLETED_RESULTS_PER_SESSION = 200;
const DEFAULT_REMOTE_TOOL_INFLIGHT_STATUS_INTERVAL_MS = 15_000;
const sessionToolStates = new Map<string, SessionToolState>();
const authorizedIdentities = new Map<string, string>();

function remoteToolInFlightStatusIntervalMs(): number {
  const raw = (process.env.TARS_REMOTE_TOOL_INFLIGHT_STATUS_INTERVAL_MS || "").trim();
  const parsed = /^\d+$/.test(raw) ? Number.parseInt(raw, 10) : NaN;
  return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_REMOTE_TOOL_INFLIGHT_STATUS_INTERVAL_MS;
}

function formatCallIds(calls: RemoteToolCall[]): string {
  return calls.map(call => call.call_id).join(",") || "(none)";
}

function commandPreview(command: unknown): string {
  const text = typeof command === "string" ? command.replace(/\s+/g, " ").trim() : "";
  return text.length <= 140 ? text : `${text.slice(0, 139)}…`;
}

function inFlightStatusMessage(call: RemoteToolCall, inFlight: InFlightRemoteToolCall): string {
  const now = Date.now();
  const elapsedSeconds = Math.max(0, Math.floor((now - inFlight.startedAtMs) / 1000));
  const deadlineSeconds = Math.max(1, Math.ceil((inFlight.deadlineMs - inFlight.startedAtMs) / 1000));
  const remainingSeconds = Math.max(0, Math.ceil((inFlight.deadlineMs - now) / 1000));
  const timeoutSeconds = Math.max(1, Math.ceil(executionTimeoutMsForCall(call) / 1000));
  const suffix = `(${elapsedSeconds}s elapsed, ${remainingSeconds}s observation remaining, local timeout ${timeoutSeconds}s, observation deadline ${deadlineSeconds}s)`;
  if (call.name === "Shell") {
    const command = commandPreview(call.args.command);
    return `Remote Shell already running locally for call_id=${call.call_id} ${suffix}; waiting for existing result.${command ? ` command=${JSON.stringify(command)}` : ""}`;
  }
  return `Remote tool execution already running locally for call_id=${call.call_id} ${suffix}; waiting for existing result.`;
}

function stateForSession(sessionId: string): SessionToolState {
  let state = sessionToolStates.get(sessionId);
  if (!state) {
    state = {
      inFlightByCallId: new Map(),
      completedByCallId: new Map(),
      timedOutByCallId: new Set(),
      deliveryInFlightByKey: new Map(),
    };
    sessionToolStates.set(sessionId, state);
  }
  return state;
}

function rememberCompletedResult(state: SessionToolState, result: RemoteToolResult): void {
  state.completedByCallId.set(result.tool_call_id, result);
  state.timedOutByCallId.delete(result.tool_call_id);
  while (state.completedByCallId.size > MAX_COMPLETED_RESULTS_PER_SESSION) {
    const oldest = state.completedByCallId.keys().next().value;
    if (oldest === undefined) {
      return;
    }
    state.completedByCallId.delete(oldest);
  }
}

function deliveryKey(turnId: string | number | undefined, callId: string): string {
  const normalizedTurnId = turnId === undefined || turnId === null ? "unknown" : String(turnId);
  return `${normalizedTurnId}\u0000${callId}`;
}

export async function deliverRemoteToolResultsOnce(
  sessionId: string,
  turnId: string | number | undefined,
  results: RemoteToolResult[],
  deliverResults: DeliverToolResults,
): Promise<void> {
  const state = stateForSession(sessionId);
  const waitFor: Promise<void>[] = [];
  const freshResults: RemoteToolResult[] = [];
  const freshKeys: string[] = [];
  const seenKeys = new Set<string>();

  for (const result of results) {
    const key = deliveryKey(turnId, result.tool_call_id);
    if (seenKeys.has(key)) {
      continue;
    }
    seenKeys.add(key);
    const inFlight = state.deliveryInFlightByKey.get(key);
    if (inFlight) {
      waitFor.push(inFlight);
      continue;
    }
    freshResults.push(result);
    freshKeys.push(key);
  }

  if (freshResults.length > 0) {
    // Coalesce concurrent POSTs only. A later leased dispatch means the
    // current backend still needs the cached result, even after an earlier ACK.
    const delivery = deliverResults(freshResults).finally(() => {
      for (const key of freshKeys) state.deliveryInFlightByKey.delete(key);
    });
    for (const key of freshKeys) {
      state.deliveryInFlightByKey.set(key, delivery);
    }
    waitFor.push(delivery);
  }

  await Promise.all(waitFor);
}

export function receiptScope(context: Readonly<ReceiptMapping>): string {
  return executionDigest([context.origin, context.owner_id, context.session_id, context.visible_session_id,
    context.repository_id, context.local_root, context.local_cwd, context.policy_revision]);
}

export async function recoverRemoteToolResult(
  context: Readonly<ReceiptMapping>, turnId: number, call: RemoteToolCall, identity: string,
  store: PersistentRemoteToolResultStore | undefined, assertCurrent: () => void,
): Promise<RemoteToolResult> {
  assertCurrent();
  const state = stateForSession(`${context.origin}\0${context.owner_id}\0${context.session_id}`);
  const pending = state.inFlightByCallId.get(call.call_id);
  const result = state.completedByCallId.get(call.call_id)
    ?? (pending ? await observeExecutionDeadline(pending.promise, [call]) : await store?.load(context.session_id, turnId, call.call_id));
  assertCurrent();
  if (result?.tool_call_id !== call.call_id || result.execution_identity !== identity || !result.delivery_proof
      || result.receipt_scope !== receiptScope(context)) throw new RemoteToolExecutionUnconfirmedError(call.call_id);
  return result;
}

export async function executeRemoteToolBatchOnce(
  sessionId: string,
  batch: RemoteToolCall[],
  workspaceDir: string,
  executeBatch: ExecuteToolBatch,
  onProgress?: RemoteToolExecutionProgress,
  completedResultStore?: PersistentRemoteToolResultStore,
  turnId?: string | number,
  authorizations?: ReadonlyMap<string, ExecutionAuthorization>,
  resultOnly?: ReadonlySet<string>,
  defaultReceipts?: ReadonlyMap<string, { identity: string; scope: string; proof?: string }>,
): Promise<RemoteToolResult[]> {
  // No coordinator state, durable cache, or execution dedup lookup precedes authorization.
  if (startupExecutionPolicy.configured && !authorizations) throw new Error('BLOCKED: execution authorization required');
  let executionStateId = sessionId;
  if (authorizations) {
    const stagedIdentities: Array<[string, string]> = [];
    for (const call of batch) {
      const auth = authorizations.get(call.call_id);
      if (!auth || auth.descriptor.session_id !== sessionId || String(auth.descriptor.turn_id) !== String(turnId)) throw new Error('BLOCKED: execution authorization identity mismatch');
      validateExecutionAuthorization(auth, call, workspaceDir);
      const identityKey = `${auth.origin}\0${auth.context.owner_id}\0${sessionId}\0${call.call_id}`;
      const identity = descriptorIdentity(auth.descriptor);
      const prior = authorizedIdentities.get(identityKey);
      if (prior && prior !== identity) throw new Error('BLOCKED: same call id has a different execution descriptor');
      const staged = stagedIdentities.find(([key]) => key === identityKey)?.[1];
      if (staged && staged !== identity) throw new Error('BLOCKED: conflicting descriptors in batch');
      stagedIdentities.push([identityKey, identity]);
      executionStateId = `${auth.origin}\0${auth.context.owner_id}\0${sessionId}`;
    }
    for (const [key, identity] of stagedIdentities) authorizedIdentities.set(key, identity);
  }
  const state = stateForSession(executionStateId);
  const resultPromises = new Map<string, Promise<RemoteToolResult>>();
  const freshCalls: RemoteToolCall[] = [];
  const uniqueCalls = Array.from(new Map(batch.map(call => [call.call_id, call])).values());
  const durableResultsByCallId = new Map<string, RemoteToolResult>();
  if (completedResultStore) {
    const durableResults = await Promise.all(uniqueCalls.map(async call => [
      call.call_id,
      state.completedByCallId.has(call.call_id)
        ? undefined
        : await completedResultStore.load(sessionId, turnId, call.call_id),
    ] as const));
    for (const [callId, result] of durableResults) {
      if (result) {
        durableResultsByCallId.set(callId, result);
      }
    }
  }
  let waitingOnInFlight = false;

  for (const call of uniqueCalls) {
    const checkBinding = (result: RemoteToolResult): RemoteToolResult => {
      const expected = defaultReceipts?.get(call.call_id);
      if (expected ? (result.execution_identity !== expected.identity || result.receipt_scope !== expected.scope)
        : (!authorizations && result.execution_identity !== undefined)) {
        throw new RemoteToolExecutionUnconfirmedError(call.call_id);
      }
      return result;
    };
    const completed = state.completedByCallId.get(call.call_id) ?? durableResultsByCallId.get(call.call_id);
    if (completed) {
      checkBinding(completed);
      if (authorizations && completed.execution_identity !== descriptorIdentity(authorizations.get(call.call_id)!.descriptor)) throw new Error('BLOCKED: durable result execution identity mismatch; do not replay');
      rememberCompletedResult(state, completed);
      resultPromises.set(call.call_id, Promise.resolve(completed));
      continue;
    }
    if (state.timedOutByCallId.has(call.call_id)) {
      state.timedOutByCallId.delete(call.call_id);
      onProgress?.(`Remote tool execution timed out previously; retrying local execution for call_id=${call.call_id}.`);
    }

    const inFlight = state.inFlightByCallId.get(call.call_id);
    if (inFlight) {
      waitingOnInFlight = true;
      onProgress?.(inFlightStatusMessage(call, inFlight));
      resultPromises.set(call.call_id, inFlight.promise.then(checkBinding));
      continue;
    }

    if (resultOnly?.has(call.call_id)) throw new RemoteToolExecutionUnconfirmedError(call.call_id);
    freshCalls.push(call);
  }

  if (freshCalls.length > 0) {
    if (authorizations && completedResultStore?.accept) {
      for (const call of freshCalls) {
        validateExecutionAuthorization(authorizations.get(call.call_id)!, call, workspaceDir);
        if (!await completedResultStore.accept(sessionId, call.call_id, descriptorIdentity(authorizations.get(call.call_id)!.descriptor))) {
          throw new RemoteToolExecutionUnconfirmedError(call.call_id);
        }
      }
    }
    const batchDeadlineMs = Date.now() + (readOnlyObservationDeadlineMs(freshCalls) ?? executionDeadlineMsForBatch(freshCalls));
    const callIds = formatCallIds(freshCalls);
    onProgress?.(`Running local remote-tool execution for call_ids=${callIds}.`);
    const freshResultsPromise = executeBatch(freshCalls, workspaceDir, { sessionId, authorizations }).then(async results => {
      const byCallId = new Map(results.map(result => [result.tool_call_id, result]));
      const normalizedResults = freshCalls.map(call => ({ ...(byCallId.get(call.call_id) ?? {
        tool_call_id: call.call_id,
        content: "ERROR: tool execution returned no result for this call_id.",
      }), ...(authorizations ? {
        execution_identity: descriptorIdentity(authorizations.get(call.call_id)!.descriptor),
        receipt_scope: receiptScope(authorizations.get(call.call_id)!.context),
        delivery_proof: executionDigest(["tars-delivery-proof-v1", authorizations.get(call.call_id)!.lease.token]),
      } : defaultReceipts?.has(call.call_id) ? {
        execution_identity: defaultReceipts.get(call.call_id)!.identity,
        receipt_scope: defaultReceipts.get(call.call_id)!.scope,
        delivery_proof: defaultReceipts.get(call.call_id)!.proof,
      } : {}) }));
      if (completedResultStore) {
        try {
          await completedResultStore.save(sessionId, turnId, normalizedResults);
        } catch (error) {
          console.error(`Failed to persist completed remote tool result for session ${sessionId}:`, error);
        }
      }
      for (const result of normalizedResults) rememberCompletedResult(state, result);
      return normalizedResults;
    });

    for (let i = 0; i < freshCalls.length; i++) {
      const call = freshCalls[i];
      // The watchdog bounds this caller's observation, not the local execution.
      // Redelivery must join this eventual promise even after observation expires.
      const eventualResult = freshResultsPromise.then(
        results => results[i],
        error => { throw error; },
      );
      const inFlightResult = eventualResult.then(
        result => {
          state.inFlightByCallId.delete(call.call_id);
          return result;
        },
        error => {
          state.inFlightByCallId.delete(call.call_id);
          throw error;
        },
      );
      void inFlightResult.catch(() => undefined); // The observing caller reports execution failure.
      state.inFlightByCallId.set(call.call_id, {
        promise: inFlightResult,
        deadlineMs: batchDeadlineMs,
        startedAtMs: Date.now(),
        call,
      });
      resultPromises.set(call.call_id, inFlightResult);
    }
  }

  if (freshCalls.length === 0 && waitingOnInFlight) {
    const intervalSeconds = Math.max(1, Math.floor(remoteToolInFlightStatusIntervalMs() / 1000));
    onProgress?.(
      `Remote tool execution already running locally; waiting for existing result (watchdog updates every ${intervalSeconds}s).`,
    );
  }

  const orderedResults = batch.map(call => resultPromises.get(call.call_id)!);
  // Every observer gets a deadline, including redeliveries and mixed batches.
  const observation = batch.length === 0 ? Promise.resolve([]) : observeExecutionDeadline(Promise.all(orderedResults), uniqueCalls, onProgress);
  if (!waitingOnInFlight || !onProgress) {
    return observation;
  }

  const callsForWatchdog = Array.from(new Map(batch.map(call => [call.call_id, call])).values());
  const intervalMs = Math.max(1000, remoteToolInFlightStatusIntervalMs());
  const watchdog = setInterval(() => {
    for (const call of callsForWatchdog) {
      const inFlight = state.inFlightByCallId.get(call.call_id);
      if (!inFlight) {
        continue;
      }
      onProgress(inFlightStatusMessage(call, inFlight));
    }
  }, intervalMs);
  if (typeof watchdog.unref === "function") {
    watchdog.unref();
  }
  try {
    return await observation;
  } finally {
    clearInterval(watchdog);
  }
}
