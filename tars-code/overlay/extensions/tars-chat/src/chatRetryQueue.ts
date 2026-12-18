import * as vscode from "vscode";

export interface QuestionAnswerSubmission {
  question_id: string;
  option_ids: string[];
  labels: string[];
  text?: string;
  scope?: "continuation" | "correction" | "new_goal";
}

export interface ApprovalDecision {
  kind: "plan" | "tool";
  decision: "approve" | "reject";
  target: string;
}

export function approvalDecision(value: unknown): ApprovalDecision | undefined {
  if (!value || typeof value !== "object") return undefined;
  const { kind, decision, target } = value as Record<string, unknown>;
  if ((kind !== "plan" && kind !== "tool") || (decision !== "approve" && decision !== "reject")) return undefined;
  if (typeof target !== "string" || !target.trim()) return undefined;
  return { kind, decision, target };
}

export interface QueuedChatRequest {
  files?: Array<{ name: string; mime: string; data: string }>;
  mode?: string;
  approval?: ApprovalDecision;
  questionAnswers?: QuestionAnswerSubmission[];
  sessionId: string;
  text: string;
  backendUrl?: string;
  queuedMessageId?: string;
  queueOriginId?: string;
  selectedNextActionSource?: string;
}

interface QueueDeps {
  diag: (line: string) => void;
  fetchImpl: typeof fetch;
  headers: () => Record<string, string>;
  activeSessionId: () => string | undefined;
  activeBackendUrl: () => string;
  retry: (request: QueuedChatRequest) => Promise<void>;
}

interface PendingQueueState {
  polling: boolean;
  requests: QueuedChatRequest[];
  timer?: ReturnType<typeof setTimeout>;
}

const RETRY_DELAY_MS = 5_000;
const pendingByWebview = new WeakMap<vscode.Webview, PendingQueueState>();

export function isBackendUnavailableResponse(status: number): boolean {
  return status === 502 || status === 503 || status === 504;
}

export function isBackendUnavailableError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /fetch failed|econnrefused|enotfound|network|connection/i.test(message);
}

function isTagNameDelimiter(ch: string): boolean {
  return ch === ">" || ch === "/" || /\s/.test(ch);
}

function asciiLower(text: string): string {
  return text.replace(/[A-Z]/g, ch => String.fromCharCode(ch.charCodeAt(0) + 32));
}

function stripHtmlToPlainText(body: string): string {
  const lower = asciiLower(body);
  const out: string[] = [];
  let i = 0;
  while (i < body.length) {
    if (body[i] !== "<") {
      out.push(body[i++]);
      continue;
    }
    const closeIdx = body.indexOf(">", i + 1);
    if (closeIdx === -1) {
      out.push(body.slice(i));
      break;
    }
    if (body.startsWith("<!--", i)) {
      const endComment = body.indexOf("-->", i + 4);
      i = endComment === -1 ? body.length : endComment + 3;
      out.push(" ");
      continue;
    }
    let nameStart = i + 1;
    const closingTag = body[nameStart] === "/";
    if (closingTag) nameStart++;
    let nameEnd = nameStart;
    if (/[a-z]/i.test(body[nameStart] || "")) {
      while (nameEnd < closeIdx && /[a-z0-9:-]/i.test(body[nameEnd])) nameEnd++;
    }
    const declaration = /^<!doctype(?:\s|>)/i.test(body.slice(i, closeIdx + 1));
    if (!declaration && (nameEnd === nameStart || !isTagNameDelimiter(body[nameEnd]))) {
      out.push(body[i++]);
      continue;
    }
    const tagName = lower.slice(nameStart, nameEnd);
    out.push(" ");
    i = closeIdx + 1;
    if (!closingTag && (tagName === "script" || tagName === "style")) {
      const endNeedle = `</${tagName}`;
      let searchFrom = i;
      let matchedEnd = -1;
      while (searchFrom < lower.length) {
        const idx = lower.indexOf(endNeedle, searchFrom);
        if (idx === -1) break;
        const after = idx + endNeedle.length;
        if (after >= lower.length || isTagNameDelimiter(lower[after])) {
          const endGt = lower.indexOf(">", after);
          matchedEnd = endGt === -1 ? body.length : endGt + 1;
          break;
        }
        searchFrom = after;
      }
      i = matchedEnd === -1 ? body.length : matchedEnd;
    }
  }
  return out.join("").replace(/\s+/g, " ").trim();
}

export function sanitizeHttpError(status: number, body: string): string {
  const plain = stripHtmlToPlainText(body);
  return `HTTP ${status}${plain ? `: ${plain}` : ""}`;
}

function ensureQueueState(webview: vscode.Webview): PendingQueueState {
  const existing = pendingByWebview.get(webview);
  if (existing) return existing;
  const created: PendingQueueState = { requests: [], polling: false };
  pendingByWebview.set(webview, created);
  return created;
}

function schedulePoll(
  webview: vscode.Webview,
  baseUrl: string,
  deps: QueueDeps,
): void {
  const state = pendingByWebview.get(webview);
  if (!state || state.polling || state.timer) return;
  state.timer = setTimeout(() => {
    void pollQueue(webview, baseUrl, deps);
  }, RETRY_DELAY_MS);
}

async function pollQueue(
  webview: vscode.Webview,
  baseUrl: string,
  deps: QueueDeps,
): Promise<void> {
  const state = pendingByWebview.get(webview);
  if (!state) return;
  state.timer = undefined;
  if (state.polling) return;
  if (!state.requests.length) {
    pendingByWebview.delete(webview);
    return;
  }

  state.polling = true;
  let requestToRetry: QueuedChatRequest | undefined;
  let shouldPollAgain = false;

  try {
    if (pendingByWebview.get(webview) !== state) return;
    const activeBackendUrl = deps.activeBackendUrl();
    if (!state.requests.some(request => request.sessionId === deps.activeSessionId() && request.backendUrl === activeBackendUrl)) {
      shouldPollAgain = true;
      return;
    }
    const res = await deps.fetchImpl(`${activeBackendUrl}/api/health`, {
      headers: deps.headers(),
      signal: AbortSignal.timeout(8_000),
    });
    if (!res.ok) {
      deps.diag(`queued chat health check returned HTTP ${res.status}; retrying`);
      shouldPollAgain = true;
      return;
    }

    if (pendingByWebview.get(webview) !== state || deps.activeBackendUrl() !== activeBackendUrl) {
      shouldPollAgain = true;
      return;
    }
    const activeSessionId = deps.activeSessionId();
    const nextIndex = state.requests.findIndex(request => request.sessionId === activeSessionId && request.backendUrl === activeBackendUrl);
    if (nextIndex === -1) {
      shouldPollAgain = true;
      return;
    }
    requestToRetry = state.requests.splice(nextIndex, 1)[0];

    webview.postMessage({
      type: "progress",
      sessionId: requestToRetry.sessionId,
      lines: ["Backend is ready. Sending queued message..."],
    });
    await deps.retry(requestToRetry);
    requestToRetry = undefined;

    if (state.requests.length > 0) {
      const next = state.requests[0];
      webview.postMessage({
        type: "progress",
        sessionId: next.sessionId,
        lines: [
          `${state.requests.length} queued message${state.requests.length === 1 ? "" : "s"} remaining; waiting for backend readiness before sending the next one.`,
        ],
      });
      shouldPollAgain = true;
      return;
    }

    pendingByWebview.delete(webview);
  } catch (err) {
    if (requestToRetry) state.requests.unshift(requestToRetry);
    deps.diag(`queued chat health check failed: ${err instanceof Error ? err.message : String(err)}`);
    shouldPollAgain = true;
  } finally {
    const latest = pendingByWebview.get(webview);
    if (latest === state) {
      state.polling = false;
      if (shouldPollAgain) schedulePoll(webview, baseUrl, deps);
      if (!state.requests.length && !state.timer) pendingByWebview.delete(webview);
    }
  }
}

export function queueChatUntilBackendReady(
  webview: vscode.Webview,
  baseUrl: string,
  request: QueuedChatRequest,
  deps: QueueDeps,
): void {
  const state = ensureQueueState(webview);
  state.requests.push({ ...request, backendUrl: baseUrl });

  const queuedCount = state.requests.length;
  webview.postMessage({
    type: "progress",
    sessionId: request.sessionId,
    lines: [
      `Backend is unavailable. Message queued (${queuedCount} total); it will be sent when the backend is ready.`,
    ],
  });
  webview.postMessage({ type: "serverLoad", activeAgentTurns: 0, load: "queued" });

  schedulePoll(webview, baseUrl, deps);
}

export function clearQueuedChatForBackend(webview: vscode.Webview): number {
  const existing = pendingByWebview.get(webview);
  if (existing?.timer) clearTimeout(existing.timer);
  pendingByWebview.delete(webview);
  return existing?.requests.length || 0;
}

export function cancelQueuedChatForSession(webview: vscode.Webview, sessionId: string | undefined): void {
  if (!sessionId) return;
  const state = pendingByWebview.get(webview);
  if (!state) return;
  state.requests = state.requests.filter(request => request.sessionId !== sessionId);
  if (!state.requests.length) clearQueuedChatForBackend(webview);
}
