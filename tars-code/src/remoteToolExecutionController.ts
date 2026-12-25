import type { ChatSurface } from "./host";
import { randomUUID } from "crypto";
import { ExecutorContextRegistry, RetryableExecutionPolicyError } from "./executorContext";
import { executionDigest, startupExecutionPolicy, validateExecutionAuthorization, type ExecutionAuthorization } from "./executionPolicy";
import { toolAvailabilityNotice } from "./toolAvailability";
import { EXECUTOR_CLOCK_DOMAIN } from "./executionTiming";
import { startRemoteShellProgress } from "./remoteShellProgress";
import { defaultReceiptScope, redeliverCompletedReceipts } from "./remoteReceiptRecovery";
import { browserBatchBlock } from "./browserBatch";

import { deliverRemoteToolResultsOnce, executeRemoteToolBatchOnce, recoverRemoteToolResult, isRemoteToolExecutionDeadlineError, RemoteToolExecutionUnconfirmedError, type PersistentRemoteToolResultStore } from "./remoteToolCoordinator";
import { isReadOnlyToolBatch } from "./remoteToolExecutionWatchdog";
import { claimToolExecutionLeases, renewToolExecutionLeases, isRetryableToolLeaseClaimError, isRetryableToolResultsError, isTurnEndedError, normalizeToolExecutionTurnId, postToolDispatchReceipt, postToolResults, startToolExecutionLeaseHeartbeat, type ToolResultPayload } from "./toolResultsTransport";

interface CreateRemoteToolExecutionControllerOptions {
  currentToolExecutionSessionId: (webview?: ChatSurface) => string;
  repositoryPathForSession: (sessionId: string) => string | undefined;
  executeToolBatchLocally: (
    batch: Array<{ call_id: string; name: string; args: Record<string, unknown> }>,
    workspaceDir: string,
    metadata?: {
      sessionId: string;
      authorizations?: ReadonlyMap<string, ExecutionAuthorization>;
      refreshLease?: (callId: string) => Promise<void>;
      isCurrent?: () => boolean;
    },
  ) => Promise<ToolResultPayload[]>;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  updateCookie: (res: Response, webview?: ChatSurface) => void;
  nodeFetch: typeof globalThis.fetch;
  serverUrl: () => string;
  tarsDiagLine: (message: string) => void;
  executorId: string;
  completedResultStore?: PersistentRemoteToolResultStore;
  executorContexts?: ExecutorContextRegistry;
}

interface ActiveDispatch {
  descriptor: string;
  observerId: string;
  receiptAccepted: boolean;
  receiptInFlight?: Promise<void>;
  progressTarget: { webview: ChatSurface; isCurrent?: () => boolean };
}

export function formatError(err: unknown): string {
  if (err instanceof Error) {
    return err.message || err.name;
  }
  return String(err);
}

export function repositoryPathForRemoteToolExecution(
  streamSessionId: string,
  repositoryPathForSession: (sessionId: string) => string | undefined,
): string | undefined {
  return repositoryPathForSession(streamSessionId);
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

function reportRetryableToolResultDeliveryExhausted(
  webview: ChatSurface,
  sid: string,
  err: unknown,
  tarsDiagLine: (message: string) => void,
): void {
  const message = `Remote tool result delivery exhausted retry attempts; leaving the backend turn running for reconnect/redelivery: ${formatError(err)}`;
  tarsDiagLine(`tool result delivery exhausted sid=${sid}: ${formatError(err)}`);
  webview.postMessage({ type: "progress", sessionId: sid, lines: [message.slice(0, 600)] });
}

function emitRemoteToolProgress(
  webview: ChatSurface,
  sid: string,
  tarsDiagLine: (message: string) => void,
  message: string,
): void {
  const bounded = message.slice(0, 600);
  tarsDiagLine(`remote tool progress sid=${sid}: ${bounded}`);
  webview.postMessage({ type: "progress", sessionId: sid, lines: [bounded] });
}

function reportUndeliverableToolResults(
  webview: ChatSurface,
  sid: string,
  err: unknown,
  tarsDiagLine: (message: string) => void,
): void {
  const message = `Remote tool results could not be delivered and were retained for redelivery: ${formatError(err)}`;
  tarsDiagLine(`tool result delivery undeliverable sid=${sid}; retained for redelivery: ${formatError(err)}`);
  webview.postMessage({ type: "chatError", sessionId: sid, text: message.slice(0, 600) });
}

export function createHandleRemoteToolExecute(opts: CreateRemoteToolExecutionControllerOptions) {
  const activeDispatches = new Map<string, ActiveDispatch>();

  function acknowledgeDispatch(
    base: string,
    sid: string,
    turnId: number,
    calls: Array<{ callId: string; dispatch: ActiveDispatch }>,
    label: string,
  ): void {
    const byObserver = new Map<string, Array<{ callId: string; dispatch: ActiveDispatch }>>();
    for (const item of calls) {
      if (item.dispatch.receiptAccepted || item.dispatch.receiptInFlight) continue;
      const group = byObserver.get(item.dispatch.observerId) ?? [];
      group.push(item);
      byObserver.set(item.dispatch.observerId, group);
    }
    for (const [observerId, group] of byObserver) {
      const callIds = group.map(item => item.callId);
      const receipt = postToolDispatchReceipt(base, sid, {
        executorId: opts.executorId, observerId, turnId, callIds,
      }, {
        fetch: opts.nodeFetch,
        requestHeaders: opts.requestHeaders,
        updateCookie: opts.updateCookie,
        diag: opts.tarsDiagLine,
        formatError,
      }, group[0].dispatch.progressTarget.webview);
      for (const item of group) item.dispatch.receiptInFlight = receipt;
      void receipt.then(
        () => {
          for (const item of group) {
            item.dispatch.receiptAccepted = true;
            item.dispatch.receiptInFlight = undefined;
          }
          opts.tarsDiagLine(`${label} tool_execute dispatch receipt accepted sid=${sid} turn_id=${turnId} call_ids=${formatToolCallIds(callIds)}`);
        },
        error => {
          for (const item of group) item.dispatch.receiptInFlight = undefined;
          opts.tarsDiagLine(`${label} tool_execute dispatch receipt failed sid=${sid} turn_id=${turnId} call_ids=${formatToolCallIds(callIds)}: ${formatError(error)}`);
        },
      );
    }
  }

  return async function handleRemoteToolExecute(
    webview: ChatSurface,
    base: string,
    sid: string | undefined,
    eventData: string,
    label: string,
    isCurrent?: () => boolean,
  ): Promise<void> {
    const resolvedSid = (sid || "").trim() || opts.currentToolExecutionSessionId(webview);
    if (!resolvedSid) {
      throw new Error("Missing session id for remote tool execution");
    }
    const td = JSON.parse(eventData) as {
      batch: Array<{ call_id: string; name: string; args: Record<string, unknown> }>;
      turn_id?: number | string;
    };
    const turnId = normalizeToolExecutionTurnId(td.turn_id);
    const origin = new URL(base).origin;
    const keyForCall = (callId: string) => JSON.stringify([origin, resolvedSid, turnId, callId]);
    for (const call of td.batch) {
      const active = activeDispatches.get(keyForCall(call.call_id));
      if (active !== undefined && active.descriptor !== JSON.stringify([call.name, call.args])) {
        throw new Error(`Conflicting active remote tool descriptor for call_id=${call.call_id}`);
      }
    }
    const freshCalls = td.batch.filter(call => !activeDispatches.has(keyForCall(call.call_id)));
    const progressTarget = { webview, isCurrent };
    const observerId = freshCalls.length > 0 ? randomUUID() : "";
    for (const call of freshCalls) {
      activeDispatches.set(keyForCall(call.call_id), {
        descriptor: JSON.stringify([call.name, call.args]),
        observerId,
        receiptAccepted: false,
        progressTarget,
      });
    }
    const activeCalls = td.batch.map(call => ({ callId: call.call_id, dispatch: activeDispatches.get(keyForCall(call.call_id))! }));
    const ownedCalls = new Map(freshCalls.map(call => [call.call_id, activeDispatches.get(keyForCall(call.call_id))!]));
    const releaseCall = (callId: string): void => {
      const key = keyForCall(callId);
      if (activeDispatches.get(key) === ownedCalls.get(callId)) activeDispatches.delete(key);
    };
    if (isCurrent?.() !== false) {
      for (const { dispatch } of activeCalls) {
        dispatch.progressTarget.webview = webview;
        dispatch.progressTarget.isCurrent = isCurrent;
      }
    }
    acknowledgeDispatch(base, resolvedSid, turnId, activeCalls, label);
    if (freshCalls.length === 0) return;
    try {
      await executeDispatch(webview, base, resolvedSid, { batch: freshCalls, browserBlock: browserBatchBlock(td.batch) },
        turnId, label, observerId, progressTarget, releaseCall);
    } finally {
      for (const call of freshCalls) releaseCall(call.call_id);
    }
  };

  async function executeDispatch(
    webview: ChatSurface,
    base: string,
    resolvedSid: string,
    td: { batch: Array<{ call_id: string; name: string; args: Record<string, unknown> }>; browserBlock?: string },
    turnId: number,
    label: string,
    observerId: string,
    progressTarget: ActiveDispatch["progressTarget"],
    releaseCall: (callId: string) => void,
  ): Promise<void> {
    const executionSessionId = resolvedSid;
    const callIds = formatToolCallIds(td.batch.map(call => call.call_id));
    const emitProgress = (message: string): void => {
      if (progressTarget.isCurrent?.() !== false) {
        emitRemoteToolProgress(progressTarget.webview, resolvedSid, opts.tarsDiagLine, message);
      }
    };
    if (progressTarget.isCurrent?.()) progressTarget.webview.postMessage({ type: "toolTurn", sessionId: resolvedSid, turnId });
    const executionStartedAt = Date.now();
    opts.tarsDiagLine(`${label} tool_execute received sid=${resolvedSid} turn_id=${turnId} call_ids=${callIds} count=${td.batch.length}`);
    emitProgress(`Remote tool request received for call_ids=${callIds}.`);
    let leaseTokens: Record<string, string> = {};
    let stopLeaseHeartbeat: (() => void) | undefined;
    let leasedBatch: typeof td.batch = [];
    const resultOnly = new Set<string>();
    const receiptReaders = new Map<string, () => Promise<ToolResultPayload>>();
    const defaultReceipts = new Map<string, { identity: string; scope: string; proof?: string }>();
    let repositoryPath: string | undefined;
    let executionAuthorizations: ReadonlyMap<string, ExecutionAuthorization> | undefined;
    const renewLease = async (callId: string) => {
      const token = leaseTokens[callId];
      if (!token) return undefined;
      const renewed = await renewToolExecutionLeases(base, executionSessionId, { turnId }, { [callId]: token }, {
        fetch: opts.nodeFetch, requestHeaders: opts.requestHeaders, updateCookie: opts.updateCookie,
        diag: opts.tarsDiagLine, formatError,
      }, webview);
      const current = renewed.get(callId);
      return current?.token === token ? current : undefined;
    };
    let preflightError: unknown;
    let preflightFailed = false;
    const callPreflightErrors = new Map<string, unknown>();
    // A retried claim can recover its original lease. Keep its key out of observer telemetry.
    const claimId = randomUUID();
    const contexts = opts.executorContexts ?? new ExecutorContextRegistry({ fetch: opts.nodeFetch,
      headers: () => opts.requestHeaders(webview), updateCookie: response => opts.updateCookie(response, webview),
      currentOrigin: opts.serverUrl, selectedLocalRoot: () => undefined, executorId: opts.executorId });
    for (let attempt = 1; attempt <= 2; attempt++) {
      try {
        const policy = await contexts.policy(base);
        const restrictive = startupExecutionPolicy.configured || policy?.configured === true;
        const mapping = restrictive && policy ? await contexts.receiptMapping(base, executionSessionId, resolvedSid, policy) : undefined;
        const context = mapping && contexts.registered(mapping);
        let leases: Awaited<ReturnType<typeof claimToolExecutionLeases>>;
        for (let claimAttempt = 1; ; claimAttempt++) {
          try {
            leases = await claimToolExecutionLeases(base, executionSessionId, {
              executorId: opts.executorId,
              claimId,
              turnId,
              callIds: td.batch.map(call => call.call_id),
              executorContextId: context?.context_id,
              deliveryOnly: restrictive && !context,
              receiptLocalPaths: mapping && executionDigest([mapping.local_root, mapping.local_cwd]),
              policyRevision: policy?.revision,
            }, {
              fetch: opts.nodeFetch,
              requestHeaders: opts.requestHeaders,
              updateCookie: opts.updateCookie,
              diag: opts.tarsDiagLine,
              formatError,
            }, webview);
            break;
          } catch (error) {
            if (claimAttempt >= 2 || !isRetryableToolLeaseClaimError(error)) throw error;
            opts.tarsDiagLine(`${label} tool_execute lease retry sid=${resolvedSid} turn_id=${turnId} call_ids=${callIds}: ${formatError(error)}`);
            await new Promise(resolve => setTimeout(resolve, 500));
          }
        }
        // Claimed tokens authorize a non-execution rejection result even if descriptor
        // validation refuses local execution. They never authorize cache/state/effects.
        leaseTokens = Object.fromEntries(td.batch.filter(call => leases.has(call.call_id))
          .map(call => [call.call_id, leases.get(call.call_id)!.token]));
        for (const [callId, lease] of leases) {
          if (lease.result_only) resultOnly.add(callId);
        }
        repositoryPath = mapping?.local_root ?? repositoryPathForRemoteToolExecution(resolvedSid, opts.repositoryPathForSession);
        const authorizations = new Map<string, ExecutionAuthorization>();
        leasedBatch = td.batch.filter(call => leases.has(call.call_id)).map(call => {
          const lease = leases.get(call.call_id)!;
          try {
            if (lease.default_receipt_identity !== undefined) {
              const proof = lease.result_only ? undefined : executionDigest(["tars-delivery-proof-v1", lease.token]);
              if (restrictive || lease.descriptor || !repositoryPath || !/^[a-f0-9]{64}$/.test(lease.default_receipt_identity)
                  || (proof && executionDigest(proof) !== lease.default_receipt_identity)) {
                throw new Error('BLOCKED: invalid default receipt grant');
              }
              defaultReceipts.set(call.call_id, { identity: lease.default_receipt_identity, proof,
                scope: defaultReceiptScope(base, resolvedSid, turnId, repositoryPath, call) });
            }
            if (lease.receipt_identity !== undefined) {
              const identity = lease.receipt_identity;
              if (!restrictive || !mapping || !lease.result_only || lease.descriptor || !/^[a-f0-9]{64}$/.test(identity)) {
                throw new Error('BLOCKED: invalid result-only grant');
              }
              receiptReaders.set(call.call_id, () => recoverRemoteToolResult(
                mapping, turnId, call, identity, opts.completedResultStore, () => contexts.assertMapping(mapping),
              ));
              return call;
            }
            if (!restrictive) {
              if (lease.descriptor) throw new Error('BLOCKED: descriptor received without matching execution policy');
              return call;
            }
            if (!lease.descriptor || !context || !policy) throw new Error('BLOCKED: authenticated execution descriptor required');
            const descriptor = lease.descriptor;
            if (descriptor.expires_at > lease.expires_at || descriptor.expires_at * 1000 <= Date.now()) throw new Error('BLOCKED: expired descriptor grant');
            if (descriptor.turn_id !== turnId || descriptor.call_id !== call.call_id) throw new Error('BLOCKED: execution turn identity mismatch');
            const authoritativeCall = { call_id: descriptor.call_id, name: descriptor.tool, args: descriptor.args };
            const auth: ExecutionAuthorization = { descriptor, context, policy, lease, origin: new URL(base).origin,
              assertCurrent: () => contexts.assertCurrent(context),
              refresh: async () => {
                contexts.assertCurrent(context);
                const current = await renewLease(call.call_id);
                if (!current) { lease.expires_at = 0; throw new Error('BLOCKED: execution lease is no longer active'); }
                lease.expires_at = current.expires_at;
              } };
            validateExecutionAuthorization(auth, authoritativeCall, context.local_root);
            authorizations.set(call.call_id, auth);
            return authoritativeCall;
          } catch (callErr) {
            callPreflightErrors.set(call.call_id, callErr);
            return call;
          }
        });
        if (leasedBatch.length === 0) {
          opts.tarsDiagLine(`${label} tool_execute lease held by another executor sid=${resolvedSid} turn_id=${turnId} call_ids=${callIds}`);
          return;
        }
        leaseTokens = Object.fromEntries(leasedBatch.map(call => [call.call_id, leases.get(call.call_id)!.token]));
        stopLeaseHeartbeat = startToolExecutionLeaseHeartbeat(
          base,
          executionSessionId,
          { turnId },
          leaseTokens,
          leases,
          {
            fetch: opts.nodeFetch,
            requestHeaders: opts.requestHeaders,
            updateCookie: opts.updateCookie,
            diag: opts.tarsDiagLine,
            formatError,
          },
          webview,
        );
        if (!repositoryPath) {
          const repoErr = new Error(`Repository context is unavailable for session ${resolvedSid}`);
          for (const call of leasedBatch) {
            if (!resultOnly.has(call.call_id) && !callPreflightErrors.has(call.call_id)) {
              callPreflightErrors.set(call.call_id, repoErr);
            }
          }
        }
        executionAuthorizations = authorizations.size ? authorizations : undefined;
        break;
      } catch (toolErr) {
        preflightError = toolErr;
        if (attempt === 1 && Object.keys(leaseTokens).length === 0
          && toolErr instanceof RetryableExecutionPolicyError) {
          opts.tarsDiagLine(`${label} tool_execute preflight retry sid=${resolvedSid} turn_id=${turnId} call_ids=${callIds}: ${formatError(toolErr)}`);
          await new Promise(resolve => setTimeout(resolve, 500));
          continue;
        }
        preflightFailed = true;
        opts.tarsDiagLine(`${label} tool_execute preflight failed sid=${resolvedSid} turn_id=${turnId} call_ids=${callIds} leased=${Object.keys(leaseTokens).length}: ${formatError(toolErr)}`);
        if (Object.keys(leaseTokens).length === 0) {
          emitProgress(
            `Remote tool execution did not start; no lease was claimed for call_ids=${callIds}. ${formatError(toolErr)}`);
          void postToolDispatchReceipt(base, executionSessionId, {
            executorId: opts.executorId,
            observerId,
            turnId,
            callIds: td.batch.map(call => call.call_id),
          }, {
            fetch: opts.nodeFetch,
            requestHeaders: opts.requestHeaders,
            updateCookie: opts.updateCookie,
            diag: opts.tarsDiagLine,
            formatError,
          }, webview, "preflight_failed").catch(error => opts.tarsDiagLine(
            `${label} tool_execute preflight failure receipt failed sid=${resolvedSid} turn_id=${turnId} call_ids=${callIds}: ${formatError(error)}`,
          ));
        }
        break;
      }
    }

    async function executeAndDeliver(group: typeof td.batch): Promise<void> {
      if (group.length === 0) return;
      const groupIds = formatToolCallIds(group.map(call => call.call_id));
      const lost = new Set<string>();
      const completedReceipts = new Map<string, ToolResultPayload>();
      let toolResults: ToolResultPayload[];
      try {
        if (preflightFailed || group.some(call => callPreflightErrors.has(call.call_id))) {
          // A rejected new preflight is not the outcome of an earlier execution.
          if (group.some(call => resultOnly.has(call.call_id))) return;
          throw preflightFailed ? preflightError : callPreflightErrors.get(group.find(call => callPreflightErrors.has(call.call_id))!.call_id);
        }
        const recover = group.length === 1 && receiptReaders.get(group[0].call_id);
        toolResults = recover ? [await recover()] : await executeRemoteToolBatchOnce(
          executionSessionId,
          group,
          repositoryPath!,
          (calls, workspaceDir, metadata) => td.browserBlock
            ? Promise.resolve(calls.map(call => ({
              tool_call_id: call.call_id, content: td.browserBlock!,
              ...(call.name === "Shell" ? { shell_execution: { state: "not_executed", code: null, output_truncated: false } } : {}),
            })))
            : opts.executeToolBatchLocally(calls, workspaceDir, {
            ...metadata, sessionId: executionSessionId,
            isCurrent: () => progressTarget.isCurrent?.() !== false,
            refreshLease: async callId => {
              if (!await renewLease(callId)) throw new Error("BLOCKED: execution lease is no longer active");
            },
          }),
          emitProgress,
          opts.completedResultStore,
          turnId,
          executionAuthorizations,
          resultOnly,
          defaultReceipts,
        );
        opts.tarsDiagLine(`${label} tool_execute local execution done sid=${resolvedSid} turn_id=${turnId} call_ids=${groupIds} duration_ms=${Date.now() - executionStartedAt}`);
        for (const result of toolResults) {
          if (result.execution_identity) {
            completedReceipts.set(result.tool_call_id, result);
            if (!leaseTokens[result.tool_call_id]) lost.add(result.tool_call_id);
          }
        }
        toolResults = toolResults.filter(result => leaseTokens[result.tool_call_id]).map(result => ({
          ...result, delivery_proof: resultOnly.has(result.tool_call_id) ? result.delivery_proof : undefined,
          ...(result.execution_timing ? { execution_timing: {
            ...result.execution_timing,
            ...(result.execution_timing.executor_clock_domain === EXECUTOR_CLOCK_DOMAIN
              && result.execution_timing.executor_started_at! >= executionStartedAt / 1000
              ? { executor_received_at: executionStartedAt / 1000 } : {}),
          } } : {}),
        }));
      } catch (toolErr) {
        opts.tarsDiagLine(`${label} tool_execute error sid=${resolvedSid} turn_id=${turnId} call_ids=${groupIds} duration_ms=${Date.now() - executionStartedAt}: ${formatError(toolErr)}`);
        if (group.some(call => resultOnly.has(call.call_id))) {
          emitProgress(`No confirmed saved result for ${groupIds}; the earlier operation was not repeated.`);
          return;
        }
        if (isRemoteToolExecutionDeadlineError(toolErr) && isReadOnlyToolBatch(group)) {
          toolResults = group.filter(call => leaseTokens[call.call_id]).map(call => ({
            tool_call_id: call.call_id,
            content: `ERROR: read-only tool ${call.name} did not complete before the local observation deadline. Its outcome is unknown; do not use this as evidence of a successful read.`,
          }));
        } else if (isRemoteToolExecutionDeadlineError(toolErr) || toolErr instanceof RemoteToolExecutionUnconfirmedError) {
          emitProgress(
            `Operation observation timed out for call_ids=${groupIds}; execution remains unconfirmed, not failed. Inspect durable operation state before any replay.`);
          return;
        } else {
          const notExecuted = preflightFailed || group.some(call => callPreflightErrors.has(call.call_id));
          toolResults = group.filter(call => leaseTokens[call.call_id]).map(call => ({
            tool_call_id: call.call_id,
            content: `ERROR: tool execution failed: ${formatError(toolErr)}`,
            ...(notExecuted && call.name === "Shell" ? { shell_execution: { state: "not_executed", code: null, output_truncated: false } } : {}),
          }));
        }
      }
      const acceptedCallIds = new Set<string>();
      const groupLeaseTokens = Object.fromEntries(group.filter(call => leaseTokens[call.call_id])
        .map(call => [call.call_id, leaseTokens[call.call_id]]));
      const postDeps = { fetch: opts.nodeFetch, requestHeaders: opts.requestHeaders, updateCookie: opts.updateCookie,
        diag: opts.tarsDiagLine, formatError, onAccepted: (ids: string[]) => ids.forEach(id => acceptedCallIds.add(id)) };
      const reportDeliveryError = (error: unknown): void => {
        if (isTurnEndedError(error)) {
          opts.tarsDiagLine(`tool results not needed sid=${resolvedSid}: ${formatError(error)}`);
          return;
        }
        const report = isRetryableToolResultsError(error) ? reportRetryableToolResultDeliveryExhausted : reportUndeliverableToolResults;
        report(progressTarget.webview, resolvedSid, error, opts.tarsDiagLine);
      };
      try {
        await deliverRemoteToolResultsOnce(
          executionSessionId,
          turnId,
          toolResults,
          (results: ToolResultPayload[]) => postToolResults(base, executionSessionId, results, {
            ...postDeps,
            onLeaseLost: ids => ids.forEach(id => lost.add(id)),
          }, webview, groupLeaseTokens, turnId),
        );
      } catch (error) {
        reportDeliveryError(error);
      }
      if (lost.size) {
        try {
          await redeliverCompletedReceipts({
            base, sid: resolvedSid, turnId, executorId: opts.executorId, contexts, webview,
            calls: td.batch.filter(call => lost.has(call.call_id)), receipts: completedReceipts,
            rootForSession: () => opts.repositoryPathForSession(resolvedSid), currentOrigin: opts.serverUrl, deps: postDeps,
          });
        } catch (error) {
          reportDeliveryError(error);
        }
      }
      for (const id of acceptedCallIds) {
        const result = completedReceipts.get(id) ?? toolResults.find(r => r.tool_call_id === id);
        if (!result) continue;
        const tool = group.find(call => call.call_id === result.tool_call_id)?.name;
        emitProgress(`Remote tool result delivered: ${tool ?? "tool"} [${id}].`);
        const notice = tool && toolAvailabilityNotice(result.content, tool);
        if (notice && progressTarget.isCurrent?.()) progressTarget.webview.postMessage({ type: "toolNotice", sessionId: resolvedSid, turnId, notice });
      }
    }

    const claimedBatch = preflightFailed ? td.batch.filter(call => leaseTokens[call.call_id]) : leasedBatch;
    const claimedIds = new Set(claimedBatch.map(call => call.call_id));
    for (const call of td.batch) {
      if (!claimedIds.has(call.call_id)) releaseCall(call.call_id);
    }
    const fileMutations = new Set(["MultiFileBulkStrReplace", "Write", "Delete"]);
    // The local executor already runs other calls concurrently; keep its serial mutation phase intact.
    const failedCalls = claimedBatch.filter(call => callPreflightErrors.has(call.call_id));
    const healthyBatch = claimedBatch.filter(call => !callPreflightErrors.has(call.call_id));
    const fresh = healthyBatch.filter(call => !resultOnly.has(call.call_id));
    const groups = [
      ...failedCalls.map(call => [call]),
      ...healthyBatch.filter(call => resultOnly.has(call.call_id)).map(call => [call]),
      ...(fresh.some(call => fileMutations.has(call.name) || call.name.startsWith("browser_"))
        ? [fresh] : fresh.map(call => [call])),
    ];
    const stopProgress = startRemoteShellProgress(executionSessionId,
      new Set(claimedBatch.filter(call => call.name === "Shell").map(call => call.call_id)),
      emitProgress);
    try {
      await Promise.all(groups.map(async group => {
        try {
          await executeAndDeliver(group);
        } finally {
          for (const call of group) releaseCall(call.call_id);
        }
      }));
    } finally {
      stopProgress();
      stopLeaseHeartbeat?.();
    }
  }
}
