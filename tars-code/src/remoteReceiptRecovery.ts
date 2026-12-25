import { randomUUID } from "crypto";
import type { ChatSurface } from "./host";
import { ExecutorContextRegistry, RetryableExecutionPolicyError } from "./executorContext";
import { executionDigest, startupExecutionPolicy } from "./executionPolicy";
import { receiptScope } from "./remoteToolCoordinator";
import { claimToolExecutionLeases, isRetryableToolLeaseClaimError, postToolResults, ToolResultsDeliveryError, type ToolResultPayload, type ToolResultPostDeps } from "./toolResultsTransport";
import type { RemoteToolCall } from "./remoteToolExecutionWatchdog";

export function defaultReceiptScope(base: string, sid: string, turn: number, root: string, call: RemoteToolCall): string {
  return executionDigest([new URL(base).origin, sid, turn, root, call.call_id, call.name, call.args]);
}

interface ReceiptRecovery {
  base: string; sid: string; turnId: number; executorId: string;
  calls: RemoteToolCall[]; receipts: ReadonlyMap<string, ToolResultPayload>;
  contexts: ExecutorContextRegistry; rootForSession: () => string | undefined;
  currentOrigin: () => string; deps: ToolResultPostDeps; webview: ChatSurface;
}

// This path has no executor: the only payloads it can post are previously completed receipts.
export async function redeliverCompletedReceipts({
  base, sid, turnId, executorId, calls, receipts, contexts, rootForSession, currentOrigin, deps, webview,
}: ReceiptRecovery) {
  const unresolved = new Set(calls.map(c => c.call_id));
  const unconfirmed = () => new ToolResultsDeliveryError(
    `Receipt delivery unconfirmed for ${[...unresolved].join(", ")}; execution was not repeated.`, { retryable: false });
  const candidates = calls.filter(c => {
    const r = receipts.get(c.call_id);
    return r?.tool_call_id === c.call_id && !!r.execution_identity && !!r.delivery_proof;
  });
  if (!candidates.length) {
    if (unresolved.size) throw unconfirmed();
    return;
  }
  if (new URL(base).origin !== new URL(currentOrigin()).origin) throw new Error("Receipt backend changed.");
  const claimId = randomUUID();
  let context: Awaited<ReturnType<ExecutorContextRegistry["receiptMapping"]>> | undefined;
  let grants!: Awaited<ReturnType<typeof claimToolExecutionLeases>>;
  for (let attempt = 1; ; attempt++) {
    try {
      const policy = await contexts.policy(base);
      const restrictive = startupExecutionPolicy.configured || policy?.configured === true;
      context = restrictive && policy ? await contexts.receiptMapping(base, sid, sid, policy) : undefined;
      if (restrictive && !context) throw unconfirmed();
      for (let claimAttempt = 1; ; claimAttempt++) {
        try {
          grants = await claimToolExecutionLeases(base, sid, {
            executorId, claimId, turnId, callIds: candidates.map(c => c.call_id), deliveryOnly: true,
            receiptLocalPaths: context && executionDigest([context.local_root, context.local_cwd]),
          }, deps, webview);
          break;
        } catch (error) {
          if (claimAttempt >= 2 || !isRetryableToolLeaseClaimError(error)) throw error;
          await new Promise(resolve => setTimeout(resolve, 500));
        }
      }
      break;
    } catch (error) {
      if (attempt >= 2 || !(error instanceof RetryableExecutionPolicyError)) throw error;
      await new Promise(resolve => setTimeout(resolve, 500));
    }
  }
  if (context) contexts.assertMapping(context);
  if (new URL(base).origin !== new URL(currentOrigin()).origin) throw new Error("Receipt backend changed.");
  const root = rootForSession();
  const tokens: Record<string, string> = {};
  const results: ToolResultPayload[] = [];
  for (const call of candidates) {
    const id = call.call_id, grant = grants.get(id), receipt = receipts.get(id);
    if (!grant?.result_only || grant.descriptor || !receipt?.execution_identity || receipt.tool_call_id !== id) continue;
    if (context) {
      if (grant.default_receipt_identity || grant.receipt_identity !== receipt.execution_identity
          || receipt.receipt_scope !== receiptScope(context)) continue;
    } else if (grant.receipt_identity || grant.default_receipt_identity !== receipt.execution_identity || !root
        || receipt.receipt_scope !== defaultReceiptScope(base, sid, turnId, root, call)
        || !receipt.delivery_proof || executionDigest(receipt.delivery_proof) !== grant.default_receipt_identity) continue;
    tokens[id] = grant.token;
    results.push(receipt);
  }
  if (results.length) {
    await postToolResults(base, sid, results, { ...deps,
      onAccepted: ids => { ids.forEach(id => unresolved.delete(id)); deps.onAccepted?.(ids); },
      onLeaseLost: ids => deps.onLeaseLost?.(ids),
    }, webview, tokens, turnId);
  }
  if (unresolved.size) throw unconfirmed();
}
