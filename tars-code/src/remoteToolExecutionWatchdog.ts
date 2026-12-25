export interface RemoteToolCall {
  call_id: string;
  name: string;
  args: Record<string, any>;
}

export type RemoteToolExecutionProgress = (message: string) => void;

const DEFAULT_TOOL_TIMEOUT_SECONDS = 60;
const DEFAULT_REMOTE_TOOL_EXECUTION_GRACE_MS = 30_000;
const MAX_REMOTE_TOOL_EXECUTION_TIMEOUT_MS = 2 * 60 * 60 * 1000;
const SHELL_TIMEOUT_CLASS_SECONDS: Record<string, number> = {
  quick: 30,
  normal: 60,
  validation: 300,
  long: 900,
};
const REMOTE_TOOL_DEFAULT_TIMEOUT_SECONDS: Record<string, number> = {
  GetPullRequestSnapshot: 120,
  GetPullRequestFile: 120,
  GetPullRequestReviewHistory: 120,
  Shell: 300,
  Read: 60,
  FileOutline: 45,
  Grep: 60,
  Glob: 45,
  WebFetch: 60,
  browser_connect: 60,
  browser_tabs: 30,
  browser_select_tab: 30,
  browser_navigate: 60,
  browser_click: 60,
  browser_type: 60,
  browser_scroll: 30,
  browser_snapshot: 30,
  browser_screenshot: 30,
  browser_console: 30,
  browser_network: 30,
  ReadLints: 300,
  MCPListTools: 60,
  MCPCallTool: 180,
  ManageMCPServers: 60,
  GenerateImage: 180,
  GenerateVideo: 900,
  GenerateNarration: 180,
  GenerateSpeech: 180,
  MultiFileBulkStrReplace: 60,
  Write: 60,
  Delete: 30,
};
const DEFAULT_MAX_TOOL_TIMEOUT_SECONDS = 3600;

function integerEnvOrDefault(name: string, fallback: number): number {
  const raw = (process.env[name] || "").trim();
  if (!/^\d+$/.test(raw)) return fallback;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

function remoteToolExecutionGraceMs(): number {
  return integerEnvOrDefault("TARS_REMOTE_TOOL_EXECUTION_GRACE_MS", DEFAULT_REMOTE_TOOL_EXECUTION_GRACE_MS);
}

function maxToolTimeoutSeconds(): number {
  return integerEnvOrDefault("TARS_MAX_TOOL_TIMEOUT_SECONDS", DEFAULT_MAX_TOOL_TIMEOUT_SECONDS);
}

function nonShellTimeoutOverrideMs(): number | undefined {
  const raw = (process.env.TARS_REMOTE_NON_SHELL_TIMEOUT_MS || "").trim();
  if (!/^\d+$/.test(raw)) return undefined;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : undefined;
}

function explicitTimeoutSeconds(value: unknown): number | undefined {
  if (typeof value === "boolean") return undefined;
  if (typeof value === "number" && Number.isInteger(value) && Number.isFinite(value) && value > 0) return value;
  if (typeof value === "string") {
    const raw = value.trim();
    if (raw.length <= 18 && /^\d+$/.test(raw)) {
      const parsed = Number.parseInt(raw, 10);
      return parsed > 0 ? parsed : undefined;
    }
  }
  return undefined;
}

export class RemoteToolExecutionDeadlineError extends Error {
  constructor(readonly timeoutMs: number, readonly callIds: string) {
    super(`Remote tool batch timed out after ${timeoutMs}ms while waiting for local execution for call_ids=${callIds}`);
    this.name = "RemoteToolExecutionDeadlineError";
  }
}

export function isRemoteToolExecutionDeadlineError(err: unknown): err is RemoteToolExecutionDeadlineError {
  return err instanceof RemoteToolExecutionDeadlineError;
}

export function executionTimeoutMsForCall(call: RemoteToolCall): number {
  const timeoutClass = typeof call.args.timeout_class === "string" ? call.args.timeout_class.trim().toLowerCase() : "";
  const classSeconds = SHELL_TIMEOUT_CLASS_SECONDS[timeoutClass];
  const requestedSeconds = explicitTimeoutSeconds(call.args.timeout_seconds);
  if (classSeconds === undefined && requestedSeconds === undefined && call.name !== "Shell") {
    const overrideMs = nonShellTimeoutOverrideMs();
    if (overrideMs !== undefined) return Math.min(Math.max(overrideMs, 1), MAX_REMOTE_TOOL_EXECUTION_TIMEOUT_MS);
  }
  const baselineSeconds = classSeconds ?? REMOTE_TOOL_DEFAULT_TIMEOUT_SECONDS[call.name] ?? DEFAULT_TOOL_TIMEOUT_SECONDS;
  return requestedSeconds === undefined
    ? baselineSeconds * 1000
    : Math.min(requestedSeconds, maxToolTimeoutSeconds()) * 1000;
}

export function executionDeadlineMsForBatch(calls: RemoteToolCall[]): number {
  const callMax = calls.reduce((maximum, call) => Math.max(maximum, executionTimeoutMsForCall(call)), 0);
  return Math.min(Math.max(callMax + remoteToolExecutionGraceMs(), 1), MAX_REMOTE_TOOL_EXECUTION_TIMEOUT_MS);
}

const READ_ONLY_TOOLS = new Set([
  "Read", "ViewImage", "FileOutline", "Grep", "Glob", "GetPullRequestSnapshot", "GetPullRequestFile", "GetPullRequestReviewHistory",
]);

export function readOnlyObservationDeadlineMs(calls: RemoteToolCall[]): number | undefined {
  if (calls.length === 0 || calls.some(call => !READ_ONLY_TOOLS.has(call.name))) return undefined;
  const toolMax = Math.max(...calls.map(executionTimeoutMsForCall));
  return Math.min(executionDeadlineMsForBatch(calls), toolMax + 5_000);
}

export function isReadOnlyToolBatch(calls: RemoteToolCall[]): boolean {
  return calls.length > 0 && calls.every(call => READ_ONLY_TOOLS.has(call.name));
}

function formatCallIds(calls: RemoteToolCall[]): string {
  return calls.map(call => call.call_id).join(",") || "(none)";
}

export function observeExecutionDeadline<T>(execution: Promise<T>, calls: RemoteToolCall[], onProgress?: RemoteToolExecutionProgress): Promise<T> {
  const timeoutMs = readOnlyObservationDeadlineMs(calls) ?? executionDeadlineMsForBatch(calls);
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      const callIds = formatCallIds(calls);
      onProgress?.(`Remote tool execution still pending after ${timeoutMs}ms for call_ids=${callIds}; awaiting redelivery observation.`);
      reject(new RemoteToolExecutionDeadlineError(timeoutMs, callIds));
    }, timeoutMs);
    execution.then(value => { clearTimeout(timer); resolve(value); }, error => { clearTimeout(timer); reject(error); });
  });
}
