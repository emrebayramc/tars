import { startupExecutionPolicy } from "./executionPolicy";
import { buildTaskUpdateMessage } from "./taskUpdateMessage";
import * as crypto from "crypto";
import type { ChatSurface } from "./host";
import { startHealthPollForStream } from "./streamHealth";
import { installStreamLivenessWatchdog } from "./streamLiveness";
import { dispatchRemoteToolExecute } from "./streamToolExecution";
import {
  type ActiveModelPayload,
  type ContextInspectorPayload,
  type LiveStreamSnapshot,
  type SkillsPayload,
  type SurfaceState,
  type UsagePayload,
} from "./watchState";
import { deliverDoneEventToWebview, deliverErrorEventToWebview, type CommentaryPayload, type LiveTurnDonePayload } from "./liveTurnState";
import { RetryableExecutionPolicyError } from "./executorContext";
import { backendScopeId } from "./backendSessionScope";
import { ignoreWorkingFiles } from "./projectFiles";
import {
  isBackendUnavailableError,
  isBackendUnavailableResponse,
  queueChatUntilBackendReady,
  sanitizeHttpError,
  type ApprovalDecision,
  type QuestionAnswerSubmission,
  type QueuedChatRequest,
} from "./chatRetryQueue";

export type { QuestionAnswerSubmission } from "./chatRetryQueue";

export interface FileAttachment {
  name: string;
  mime: string;
  data: string;
}

interface ChatStreamControllerOptions {
  surfaceState: (webview: ChatSurface) => SurfaceState;
  setSurfaceSession: (webview: ChatSurface, sessionId: string) => void;
  activeAborts: Map<string, AbortController>;
  stopWatchStream: (webview: ChatSurface) => void;
  setWatchResumeCursor: (webview: ChatSurface, snapshot?: LiveStreamSnapshot | null) => void;
  advanceWatchResumeCursor: (webview: ChatSurface, eventType: string, charCount?: number) => void;
  reconnectAfterChatStreamDrop: (webview: ChatSurface, chatSessionId: string) => Promise<void>;
  startWatchStream: (webview: ChatSurface) => void;
  requestHeaders: (webview: ChatSurface) => Record<string, string>;
  providerHeaders: (webview: ChatSurface) => Promise<Record<string, string>>;
  nodeFetch: typeof globalThis.fetch;
  serverUrl: () => string;
  updateCookie: (res: Response, webview?: ChatSurface) => void;
  initPanel: (webview: ChatSurface, preserveStreaming?: boolean) => Promise<void>;
  formatError: (err: unknown) => string;
  tarsDiagLine: (line: string) => void;
  handleRemoteToolExecute: (
    webview: ChatSurface,
    base: string,
    sid: string | undefined,
    eventData: string,
    label: string,
    isCurrent?: () => boolean,
  ) => Promise<void>;
  broadcastToWebviews: (message: Record<string, unknown>) => void;
  gatherWorkspaceContext: (wsFolder: string, diag: (line: string) => void) => string | undefined;
  gatherLocalProjectSkills: (wsFolder: string) => string | undefined;
  collectIdeContext: (repositoryPath: string) => string | undefined;
  repositoryPathForSession: (sessionId: string | undefined) => string | undefined;
  recordedRepositoryPathForSession: (sessionId: string | undefined) => string | undefined;
  prepareExecutionContext?: (webview: ChatSurface, sessionId: string, workspaceDir: string) => Promise<void>;
}

export interface ChatStreamController {
  handleChat(
    webview: ChatSurface,
    text: string,
    files?: FileAttachment[],
    mode?: string,
    approval?: ApprovalDecision,
    questionAnswers?: QuestionAnswerSubmission[],
    queuedMessageId?: string,
    queueOriginId?: string,
    selectedNextActionSource?: string,
  ): Promise<void>;
  retryQueuedChat(webview: ChatSurface, request: QueuedChatRequest): Promise<void>;
}

const VALID_CHAT_MODES = new Set(["auto", "execute", "plan", "investigate", "video"]);
const CONNECT_NOTICE_MS = 3_000;
const CONNECT_TIMEOUT_MS = 120_000;
export function createChatStreamController(opts: ChatStreamControllerOptions): ChatStreamController {
  async function handleChat(
    webview: ChatSurface,
    text: string,
    files?: FileAttachment[],
    mode?: string,
    approval?: ApprovalDecision,
    questionAnswers?: QuestionAnswerSubmission[],
    queuedMessageId?: string,
    queueOriginId?: string,
    selectedNextActionSource?: string,
  ): Promise<void> {
    const scope = backendScopeId(opts.serverUrl());
    const state = opts.surfaceState(webview);
    let chatSessionId = state.currentSessionId;
    if (!chatSessionId) {
      if (startupExecutionPolicy.configured) {
        webview.postMessage({ type: "chatError", text: "BLOCKED: start a session in a repository first" });
        return;
      }
      chatSessionId = crypto.randomUUID();
      opts.setSurfaceSession(webview, chatSessionId);
      webview.postMessage({ type: "chatSessionBound", sessionId: chatSessionId, queueOriginId });
    }
    const abortKey = chatSessionId;

    const prev = opts.activeAborts.get(abortKey);
    if (prev) {
      prev.abort();
      opts.activeAborts.delete(abortKey);
    }

    opts.stopWatchStream(webview);
    opts.setWatchResumeCursor(webview, null);

    const wsFolder = opts.repositoryPathForSession(chatSessionId);
    if (!wsFolder) {
      const missing = opts.recordedRepositoryPathForSession(chatSessionId);
      webview.postMessage({
        type: "chatError",
        sessionId: chatSessionId,
        text: missing
          ? `TARS can’t find this chat’s folder: ${missing}\nMove it back to continue here, or choose “+ Add repository” to add its new location and start a new chat.`
          : "TARS doesn’t know which folder this chat belongs to. Start a new chat in the repository you want.",
      });
      opts.startWatchStream(webview);
      return;
    }

    const base = opts.serverUrl();
    const requestSessionId = chatSessionId;
    const abort = new AbortController();
    opts.activeAborts.set(abortKey, abort);
    const ownsScope = (): boolean =>
      scope === backendScopeId(opts.serverUrl()) && opts.activeAborts.get(abortKey) === abort;
    const isCurrent = (): boolean => !abort.signal.aborted && ownsScope();
    function clearAbort(): void {
      if (opts.activeAborts.get(abortKey) === abort) opts.activeAborts.delete(abortKey);
    }
    async function queueUntilBackendReady(): Promise<void> {
      if (abort.signal.aborted || scope !== backendScopeId(opts.serverUrl())
          || opts.surfaceState(webview).currentSessionId !== chatSessionId) return;
      clearAbort();
      queueChatUntilBackendReady(webview, base, {
        files, mode, approval, questionAnswers, sessionId: requestSessionId,
        text, queuedMessageId, queueOriginId, selectedNextActionSource,
      }, {
        diag: opts.tarsDiagLine,
        fetchImpl: opts.nodeFetch,
        headers: () => opts.requestHeaders(webview),
        activeSessionId: () => opts.surfaceState(webview).currentSessionId,
        activeBackendUrl: opts.serverUrl,
        retry: (request) => retryQueuedChat(webview, request),
      });
      try {
        await opts.initPanel(webview, true);
      } catch (error) {
        opts.tarsDiagLine(`Queued chat panel refresh failed for sid=${requestSessionId}: ${opts.formatError(error)}`);
      }
    }
    try { await ignoreWorkingFiles(wsFolder); }
    catch (error) { opts.tarsDiagLine(`Could not keep TARS's working files out of Git in ${wsFolder}: ${opts.formatError(error)}`); }
    try { await opts.prepareExecutionContext?.(webview, chatSessionId, wsFolder); }
    catch (error) {
      const current = isCurrent();
      clearAbort();
      if (!current) return;
      if (error instanceof RetryableExecutionPolicyError) {
        await queueUntilBackendReady();
        return;
      }
      webview.postMessage({ type: 'chatError', sessionId: chatSessionId, text: `Execution permission preparation failed: ${opts.formatError(error)}` });
      opts.startWatchStream(webview);
      return;
    }
    if (!isCurrent()) {
      clearAbort();
      return;
    }
    let livenessTripped = false;
    let streamAccepted = false;
    let receivedStreamEvent = false;

    const fd = new FormData();
    fd.append("message", text);
    fd.append("session_id", chatSessionId);
    if (queuedMessageId) fd.append("queued_message_id", queuedMessageId);
    if (queueOriginId) fd.append("queue_origin_id", queueOriginId);
    if (selectedNextActionSource) fd.append("selected_next_action_source", selectedNextActionSource);
    if (wsFolder) { fd.append("workspace_dir", wsFolder); }
    if (mode && VALID_CHAT_MODES.has(mode)) { fd.append("mode", mode); }
    if (approval) { fd.append("approval", JSON.stringify(approval)); }
    if (questionAnswers?.length) {
      fd.append("question_answers", JSON.stringify(questionAnswers));
    }
    const wsCtx = opts.gatherWorkspaceContext(wsFolder ?? "", opts.tarsDiagLine);
    if (wsCtx) { fd.append("workspace_context", wsCtx); }
    const localSkills = opts.gatherLocalProjectSkills(wsFolder ?? "");
    if (localSkills) { fd.append("local_project_skills", localSkills); }
    const ideCtx = opts.collectIdeContext(wsFolder ?? "");
    if (ideCtx) { fd.append("ide_context", ideCtx); }
    for (const f of files ?? []) {
      const bytes = Buffer.from(f.data, "base64");
      fd.append("files", new Blob([bytes], { type: f.mime }), f.name);
    }

    let providerHeaders: Record<string, string>;
    try {
      providerHeaders = await opts.providerHeaders(webview);
    } catch {
      const current = isCurrent();
      clearAbort();
      if (current) {
        webview.postMessage({
          type: "chatError",
          sessionId: chatSessionId,
          text: "Could not read the saved provider credentials. Check TARS Settings and try again.",
        });
        opts.startWatchStream(webview);
      }
      return;
    }
    if (!isCurrent()) { clearAbort(); return; }

    state.chatStreamOwnsLiveEvents = true;
    webview.postMessage({ type: "streamConnecting" });

    const connectStartedAt = Date.now();
    let connectTimedOut = false;
    const connectNotice = setInterval(() => {
      if (!isCurrent()) return;
      const waitedSec = Math.round((Date.now() - connectStartedAt) / 1000);
      webview.postMessage({
        type: "progress",
        sessionId: chatSessionId,
        lines: [`Waiting for the backend to accept this message (${waitedSec}s)...`],
      });
    }, CONNECT_NOTICE_MS);
    const connectTimeout = setTimeout(() => {
      if (!isCurrent()) return;
      connectTimedOut = true;
      opts.tarsDiagLine(
        `chat stream sid=${chatSessionId}: backend did not respond in ` +
          `${Math.round(CONNECT_TIMEOUT_MS / 1000)}s before the stream started — aborting`,
      );
      abort.abort();
    }, CONNECT_TIMEOUT_MS);
    const clearConnectWatchdog = (): void => {
      clearInterval(connectNotice);
      clearTimeout(connectTimeout);
    };

    try {
      const res = await opts.nodeFetch(`${base}/api/chat/stream`, {
        method: "POST", body: fd, headers: providerHeaders, redirect: "error", signal: abort.signal,
      });
      clearConnectWatchdog();
      if (!isCurrent()) { clearAbort(); return; }
      opts.updateCookie(res, webview);
      webview.postMessage({ type: "backendStatus", online: true });

      if (!res.ok || !res.body) {
        const errText = await res.text().catch(() => `HTTP ${res.status}`);
        if (!isCurrent()) { clearAbort(); return; }
        clearAbort();
        state.chatStreamOwnsLiveEvents = false;
        if (res.status === 409 && queuedMessageId) {
          let code: unknown;
          try { code = JSON.parse(errText)?.error; }
          catch (error) { opts.tarsDiagLine(`Chat conflict was not JSON: ${opts.formatError(error)}`); }
          if (code === "session_draining") {
            webview.postMessage({
              type: "queuedChatDeferred", backendScope: scope, sessionId: chatSessionId, queuedMessageId,
            });
            if (opts.surfaceState(webview).currentSessionId === chatSessionId) opts.startWatchStream(webview);
            return;
          }
        }
        // A gateway timeout may follow an accepted turn; resend only when the
        // backend can deduplicate it by queued_message_id.
        if (isBackendUnavailableResponse(res.status) && (res.status !== 504 || queuedMessageId)) {
          await queueUntilBackendReady();
          return;
        }
        // Loading the session redraws the chat, so the error comes after it.
        await opts.initPanel(webview, true);
        webview.postMessage({ type: "chatError", sessionId: chatSessionId, text: sanitizeHttpError(res.status, errText).slice(0, 600) });
        return;
      }
      streamAccepted = true;

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let eventType = "";
      let eventData = "";
      let receivedTerminal = false;
      let closeAfterTerminal = false;

      let healthPollId: ReturnType<typeof setInterval> | undefined;
      healthPollId = startHealthPollForStream(webview, abort.signal, base, () => opts.requestHeaders(webview));
      const liveness = installStreamLivenessWatchdog({
        abort,
        label: "chat stream",
        sessionId: chatSessionId,
        diag: (line: string) => {
          livenessTripped = true;
          opts.tarsDiagLine(line);
          webview.postMessage({
            type: "progress",
            sessionId: chatSessionId,
            lines: ["The remote-execution channel stopped receiving server events; reconnecting before a pending tool request can time out."],
          });
        },
        onTimeout: () => {
          void reader.cancel().catch(error => opts.tarsDiagLine(
            `chat stream sid=${chatSessionId}: failed to cancel stalled reader: ${opts.formatError(error)}`,
          ));
        },
      });
      try {
        while (true) {
          liveness.waitingForBytes();
          const { done, value } = await reader.read();
          liveness.gotBytes();
          if (done) break;
          if (!isCurrent() || opts.surfaceState(webview).currentSessionId !== chatSessionId) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() || "";

          for (const rawLine of lines) {
            const line = rawLine.replace(/\r$/, "");
            if (line.startsWith("event: ")) {
              eventType = line.slice(7).trim();
            } else if (line.startsWith("data: ")) {
              eventData = line.slice(6);
            } else if (line === "" && eventType && (eventData || eventType === "ping")) {
              if (!isCurrent() || opts.surfaceState(webview).currentSessionId !== chatSessionId) break;
              if (eventType === "turn_accepted") {
                const accepted = JSON.parse(eventData) as { session_id?: string; queued_message_id?: string };
                if (queuedMessageId && accepted.session_id === chatSessionId && accepted.queued_message_id === queuedMessageId) {
                  webview.postMessage({ type: "queuedMessageAccepted", sessionId: chatSessionId, queuedMessageId, queueOriginId });
                }
                receivedStreamEvent = true;
                eventType = "";
                eventData = "";
                continue;
              }
              receivedStreamEvent = true;

              if (eventType === "ping") {
                webview.postMessage({ type: "streamPing" });
              } else if (eventType === "admission_progress") {
                const d = JSON.parse(eventData) as { text: string };
                webview.postMessage({ type: "progress", sessionId: chatSessionId, lines: [d.text] });
              } else if (eventType === "progress") {
                const d = JSON.parse(eventData) as { text: string };
                opts.advanceWatchResumeCursor(webview, "progress");
                webview.postMessage({ type: "progress", sessionId: chatSessionId, lines: [d.text] });
              } else if (eventType === "text_delta") {
                const d = JSON.parse(eventData) as { delta: string };
                opts.advanceWatchResumeCursor(webview, "text_delta", d.delta.length);
                webview.postMessage({ type: "text_delta", sessionId: chatSessionId, delta: d.delta });
              } else if (eventType === "reasoning_delta") {
                const d = JSON.parse(eventData) as { delta: string };
                opts.advanceWatchResumeCursor(webview, "reasoning_delta", d.delta.length);
                webview.postMessage({ type: "reasoning_delta", sessionId: chatSessionId, delta: d.delta });
              } else if (eventType === "commentary") {
                const d = JSON.parse(eventData) as CommentaryPayload;
                opts.advanceWatchResumeCursor(webview, "commentary");
                webview.postMessage({ type: "commentary", sessionId: chatSessionId, ...d });
              } else if (eventType === "done") {
                const d = JSON.parse(eventData) as LiveTurnDonePayload;
                deliverDoneEventToWebview({
                  webview,
                  sessionId: chatSessionId,
                  state,
                  payload: d,
                });
                receivedTerminal = true;
                closeAfterTerminal = true;
              } else if (eventType === "tool_execute") {
                dispatchRemoteToolExecute({
                  execute: () => opts.handleRemoteToolExecute(webview, base, chatSessionId, eventData, "chat",
                    isCurrent),
                  formatError: opts.formatError,
                  tarsDiagLine: opts.tarsDiagLine,
                  context: `chat stream sid=${chatSessionId}: remote tool execution failed`,
                });
              } else if (eventType === "error") {
                const d = JSON.parse(eventData) as { text: string };
                deliverErrorEventToWebview({
                  webview,
                  sessionId: chatSessionId,
                  state,
                  payload: d,
                });
                receivedTerminal = true;
                closeAfterTerminal = true;
              } else if (eventType === "fileChanged") {
                opts.advanceWatchResumeCursor(webview, "fileChanged");
              } else if (eventType === "taskUpdate") {
                webview.postMessage(buildTaskUpdateMessage(chatSessionId, eventData));
              } else if (eventType === "contextUpdate") {
                const d = JSON.parse(eventData) as ContextInspectorPayload;
                webview.postMessage({ type: "contextUpdate", sessionId: chatSessionId, contextInspector: d });
              } else if (eventType === "skillUpdate") {
                const d = JSON.parse(eventData) as SkillsPayload;
                opts.broadcastToWebviews({ type: "skillUpdate", sessionId: chatSessionId, skills: d });
              } else if (eventType === "modelUpdate") {
                const d = JSON.parse(eventData) as ActiveModelPayload;
                opts.broadcastToWebviews({ type: "modelUpdate", sessionId: chatSessionId, activeModel: d });
              } else if (eventType === "usageUpdate") {
                const d = JSON.parse(eventData) as UsagePayload;
                opts.broadcastToWebviews({ type: "usageUpdate", sessionId: chatSessionId, usage: d });
              }

              eventType = "";
              eventData = "";
              if (closeAfterTerminal) {
                break;
              }
            }
          }
          if (closeAfterTerminal) {
            break;
          }
        }
      } finally {
        liveness.dispose();
        if (healthPollId) {
          clearInterval(healthPollId);
        }
        if (isCurrent()) {
          webview.postMessage({ type: "serverLoad", activeAgentTurns: 0, load: "idle" });
          state.chatStreamOwnsLiveEvents = false;
        }
      }

      if (!ownsScope()) { clearAbort(); return; }
      if (abort.signal.aborted) {
        clearAbort();
        if (livenessTripped && opts.surfaceState(webview).currentSessionId === chatSessionId) {
          await opts.reconnectAfterChatStreamDrop(webview, chatSessionId);
        }
        return;
      }

      if (!receivedTerminal && opts.surfaceState(webview).currentSessionId === chatSessionId) {
        await opts.reconnectAfterChatStreamDrop(webview, chatSessionId);
      }
      clearAbort();
      if (receivedTerminal && opts.surfaceState(webview).currentSessionId === chatSessionId) {
        opts.startWatchStream(webview);
      }
    } catch (e: unknown) {
      clearConnectWatchdog();
      if (!ownsScope()) { clearAbort(); return; }
      state.chatStreamOwnsLiveEvents = false;
      clearAbort();
      if (connectTimedOut) {
        webview.postMessage({
          type: "progress",
          sessionId: chatSessionId,
          lines: ["Message acceptance is not confirmed yet. Reconnecting to check the same session."],
        });
        if (opts.surfaceState(webview).currentSessionId === chatSessionId) {
          await opts.reconnectAfterChatStreamDrop(webview, chatSessionId);
        } else {
          await opts.initPanel(webview, true);
        }
        return;
      }
      if (e instanceof Error && e.name === "AbortError") {
        if (livenessTripped && opts.surfaceState(webview).currentSessionId === chatSessionId) {
          await opts.reconnectAfterChatStreamDrop(webview, chatSessionId);
        }
        return;
      }
      if (opts.surfaceState(webview).currentSessionId !== chatSessionId) return;
      if (!streamAccepted || !receivedStreamEvent) {
        if (isBackendUnavailableError(e)) {
          await queueUntilBackendReady();
          return;
        }
        await opts.initPanel(webview, true);
        webview.postMessage({ type: "chatError", sessionId: chatSessionId, text: opts.formatError(e).slice(0, 600) });
        return;
      }
      await opts.reconnectAfterChatStreamDrop(webview, chatSessionId);
    }
  }

  async function retryQueuedChat(webview: ChatSurface, request: QueuedChatRequest): Promise<void> {
    if (opts.surfaceState(webview).currentSessionId !== request.sessionId ||
        (request.backendUrl && opts.serverUrl() !== request.backendUrl)) {
      throw new Error('Queued chat session or backend is no longer selected');
    }
    await handleChat(
      webview,
      request.text,
      request.files,
      request.mode,
      request.approval,
      request.questionAnswers,
      request.queuedMessageId,
      request.queueOriginId,
      request.selectedNextActionSource,
    );
  }

  return {
    handleChat,
    retryQueuedChat,
  };
}
