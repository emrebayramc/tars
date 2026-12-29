import { describeError } from "./backendConfig";
import { host, type ChatSurface } from "./host";
import { deleteSessionHistoryCache } from "./sessionHistoryCache";
import { forgetBackendRepository } from "./repositoryContext";
import { backendScopeId } from "./backendSessionScope";

import {
  applyCode,
  openFileAtLine,
  openPath,
  openRepositoryFile,
} from "./webviewRepositoryActions";
import { createPullRequestReviewActions } from "./pullRequestReviewActions";
import { pickSessionEffort, pickSessionModel } from "./sessionModelSelection";
import { handleChatResourceMessage } from "./webviewChatResources";
import { createRequestInspectorController } from "./requestInspectorController";
import { approvalDecision } from "./chatRetryQueue";
import type { FileAttachment } from "./chatStreamController";
import type {
  OpenedSession,
  StartSessionRequest,
  WebviewMessageController,
  WebviewMessageControllerOptions,
} from "./webviewMessageTypes";

const SKILL_IMPROVEMENT_REVIEW_PROMPT = [
  "Skill Improvement Review request.",
  "This is a high-complexity session-learning task; use the highest-capability model available if runtime model routing supports it.",
  "Analyze the last 5 turns of this session plus any visible structured session markers or tool evidence for reusable efficiency/correctness lessons.",
  "Choose any relevant catalog skills before analyzing.",
  "Constraints: no fallbacks, no regex/string-match routing, no silent skill writes, and no quality tradeoff for speed.",
  "If a durable project skill should be created or updated, propose the exact .tars/skills/*.md change with rationale and ask for approval before writing.",
  "If no skill change is warranted, report a no-op with the reason.",
].join("\n");

export function createWebviewMessageController(
  opts: WebviewMessageControllerOptions,
): WebviewMessageController {
  const pullRequestActions = createPullRequestReviewActions(opts, openNewSession);
  const requestInspector = createRequestInspectorController(opts);

  async function revealSessionInChatPanel(
    source: ChatSurface,
    sessionId: string,
    sessionMessage: Record<string, unknown>,
  ): Promise<void> {
    if (sessionMessage.backendScope !== backendScopeId(opts.serverUrl())) return;
    if (opts.revealPanelForSession(sessionId)) {
      return;
    }
    await opts.openTarsPanel({ pinnedSessionId: sessionId });
    if (sessionMessage.backendScope !== backendScopeId(opts.serverUrl())) return;
    const chatWebview = opts.getChatPanelWebview();
    if (chatWebview) {
      opts.adoptSessionMessage(chatWebview, source, sessionMessage);
    }
  }

  /** The latest title. The one a page sends can be older. */
  function sessionTitle(sessionId: unknown, fromPage: unknown): string {
    const known = opts.getLastKnownSessions().find(session => session.id === sessionId)?.title;
    return String(known || fromPage || "").trim() || "Untitled";
  }

  /** Creates a session and opens it in its own page, so other chats keep their queue and draft. */
  async function openNewSession(repositoryPath: string, model: string, effort?: string): Promise<OpenedSession | undefined> {
    const dashboardWebview = opts.getDashboardWebview();
    if (!dashboardWebview) return undefined;
    const scope = backendScopeId(opts.serverUrl());
    const sessionMessage = await opts.newSession(dashboardWebview, repositoryPath, model, effort);
    const sessionId = String(sessionMessage?.sessionId || "").trim();
    if (!sessionMessage || !sessionId || scope !== backendScopeId(opts.serverUrl())) return undefined;
    await opts.openTarsPanel({ pinnedSessionId: sessionId });
    const webview = opts.getChatPanelWebview();
    if (!webview || scope !== backendScopeId(opts.serverUrl())) return undefined;
    opts.stopWatchStream(webview);
    opts.setSurfaceSession(webview, sessionId);
    opts.setLastKnownHistoryLength(webview, 0);
    opts.setWatchResumeCursor(webview, null);
    webview.postMessage(sessionMessage);
    opts.startWatchStream(webview);
    return { sessionId, webview };
  }

  /** Saves a session's model and effort. True once the backend confirms the one that changed. */
  async function saveSessionChoice(
    webview: ChatSurface, sessionId: string, changed: "model" | "effort", choice: { model: string; effort?: string },
  ): Promise<boolean> {
    const scope = backendScopeId(opts.serverUrl());
    try {
      const providerHeaders = await opts.providerHeaders(webview);
      if (scope !== backendScopeId(opts.serverUrl())) return false;
      const response = await opts.nodeFetch(`${opts.serverUrl()}/api/sessions/${encodeURIComponent(sessionId)}/model`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...providerHeaders },
        body: JSON.stringify(choice),
        redirect: "error",
      });
      const payload = await response.json() as {
        ok?: unknown; error?: string; session_id?: unknown; model?: unknown; effort?: unknown;
      };
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      if (scope !== backendScopeId(opts.serverUrl())) return false;
      if (payload.ok !== true || payload.session_id !== sessionId || payload[changed] !== choice[changed]) {
        throw new Error(`Backend did not confirm the selected ${changed} for this session`);
      }
      return true;
    } catch (err) {
      if (scope === backendScopeId(opts.serverUrl())) host().ui.error(`Could not change ${changed}: ${describeError(err)}`);
      return false;
    }
  }

  async function startSession(webview: ChatSurface, request: StartSessionRequest): Promise<boolean> {
    const { repositoryId, repositoryPath: repositoryPathHint, firstMessage } = request;
    const scope = backendScopeId(opts.serverUrl());
    const model = request.model || await pickSessionModel("Choose a model for the new TARS session", {
      fetch: opts.nodeFetch, serverUrl: opts.serverUrl,
      requestHeaders: () => opts.providerHeaders(webview),
      authHeaders: () => opts.requestHeaders(webview),
      configureQwen: opts.configureQwen,
    });
    if (!model || scope !== backendScopeId(opts.serverUrl())) {
      return false;
    }
    if (repositoryId && repositoryPathHint) {
      opts.registerBackendRepository(repositoryId, repositoryPathHint);
    }
    const repositoryPath = repositoryId ? opts.repositoryPathForId(repositoryId) : repositoryPathHint;
    if (!repositoryPath) {
      host().ui.warn(
        "This repository has no checkout on this machine. Use \u201c+ Add repository\u201d to point TARS at your local clone.",
      );
      return false;
    }
    const opened = await openNewSession(repositoryPath, model, request.effort);
    if (opened && firstMessage) opened.webview.postMessage({ type: "sendPrompt", sessionId: opened.sessionId, ...firstMessage });
    return !!opened;
  }

  async function handleWebviewMessage(webview: ChatSurface, msg: unknown): Promise<void> {
    if (!msg || typeof msg !== "object") {
      return;
    }
    const typed = msg as Record<string, unknown>;

    if (typed.type === "inspectLlmRequests") {
      const sessionId = opts.surfaceState(webview).currentSessionId;
      if (typed.sessionId && typed.sessionId !== sessionId) return;
      requestInspector.open(webview, typeof typed.turnUid === "string" ? typed.turnUid : undefined);
      return;
    }
    if (await handleChatResourceMessage(opts, webview, typed)) {
      return;
    }
    if (await pullRequestActions.handle(webview, typed)) {
      return;
    }
    if (typed.type === "chat") {
      await opts.handleChat(
        webview,
        typed.text as string,
        typed.files as FileAttachment[] | undefined,
        typed.mode as string | undefined,
        approvalDecision(typed.approval),
        typed.questionAnswers as import("./chatStreamController").QuestionAnswerSubmission[] | undefined,
        typed.queuedMessageId as string | undefined,
        typed.queueOriginId as string | undefined,
        typed.selectedNextActionSource as string | undefined,
      );
      return;
    }
    if (typed.type === "changeSessionModel") {
      const scope = backendScopeId(opts.serverUrl());
      const sessionId = String(typed.sessionId || "").trim();
      if (!sessionId || opts.surfaceState(webview).currentSessionId !== sessionId) return;
      const model = await pickSessionModel("Change model for this TARS session", {
        fetch: opts.nodeFetch, serverUrl: opts.serverUrl,
        requestHeaders: () => opts.providerHeaders(webview),
        authHeaders: () => opts.requestHeaders(webview),
        configureQwen: opts.configureQwen,
      }, String(typed.currentModel || ""));
      if (!model || model === typed.currentModel || scope !== backendScopeId(opts.serverUrl()) ||
          opts.surfaceState(webview).currentSessionId !== sessionId) return;
      const name = model.split("/").pop();
      const confirm = await host().ui.modal(
        "info", `Change this chat to ${name}?`,
        "The chat is kept. Your next message sends all of it to the new model, which can cost more than usual.",
        "Change model",
      );
      if (confirm !== "Change model" || scope !== backendScopeId(opts.serverUrl()) ||
          opts.surfaceState(webview).currentSessionId !== sessionId) return;
      // TARS tries the new model first, which takes a few seconds.
      opts.broadcastToWebviews({ type: "modelChanging", sessionId, name });
      if (await saveSessionChoice(webview, sessionId, "model", { model })) {
        opts.broadcastToWebviews({ type: "modelUpdate", sessionId, sessionModel: model, activeModel: { model, display_name: name } });
      }
      opts.broadcastToWebviews({ type: "modelChanging", sessionId });
      return;
    }
    if (typed.type === "changeSessionEffort") {
      const sessionId = String(typed.sessionId || "").trim();
      if (!sessionId || opts.surfaceState(webview).currentSessionId !== sessionId) return;
      const scope = backendScopeId(opts.serverUrl());
      const effort = await pickSessionEffort(String(typed.currentEffort || ""));
      if (!effort || effort === typed.currentEffort || scope !== backendScopeId(opts.serverUrl())) return;
      if (await saveSessionChoice(webview, sessionId, "effort", { model: String(typed.model || ""), effort })) {
        opts.broadcastToWebviews({ type: "effortUpdate", sessionId, sessionEffort: effort });
      }
      return;
    }
    if (typed.type === "cancelChat") {
      opts.cancelChat(webview);
      return;
    }
    if (typed.type === "injectIntoTurn") {
      await opts.injectIntoTurn(
        webview,
        String(typed.text || ""),
        typed.files as FileAttachment[] | undefined,
        typeof typed.messageId === "string" ? typed.messageId : undefined,
        typeof typed.sessionId === "string" ? typed.sessionId : undefined,
      );
      return;
    }
    if (typed.type === "webviewReady") return opts.initPanel(webview, true);
    if (typed.type === "reloadSession") return opts.initPanel(webview);
    if (typed.type === "startBackend") return opts.startBackend();
    if (typed.type === "checkHealth") return opts.checkHealth(webview);
    if (typed.type === "openSettings") return opts.loadSettings(webview);
    if (typed.type === "saveSettings") return opts.saveSettings(webview, typed.settings as Record<string, string>);
    if (typed.type === "loadUserRules") return opts.loadUserRules(webview);
    if (typed.type === "saveUserRules") return opts.saveUserRules(webview, typed.text as string);
    if (typed.type === "loadAllowedFolders") return opts.loadAllowedFolders(webview);
    if (typed.type === "removeAllowedFolder") return opts.removeAllowedFolder(webview, typed.folder as string);
    if (typed.type === "newSession") {
      await startSession(webview, { repositoryPath: opts.repositoryPathForSession(opts.surfaceState(webview).currentSessionId) });
      return;
    }
    if (typed.type === "cachedTabInvalidated") {
      opts.tarsDiagLine(
        `cached tab invalidated sid=${String(typed.sessionId || "(none)")} reason=${String(typed.reason || "(none)")}`,
      );
      return;
    }
    if (typed.type === "selectSession") {
      const sessionId = String(typed.sessionId || "");
      if (!sessionId) return;
      const cacheState = String(typed.cacheState || "unknown");
      const cacheReason = String(typed.cacheReason || "(none)");
      opts.tarsDiagLine(`cached tab decision sid=${sessionId} state=${cacheState} reason=${cacheReason}`);
      const dashboardWebview = opts.getDashboardWebview();
      const fromDashboard = dashboardWebview !== undefined && webview === dashboardWebview;
      const alreadyOpen = fromDashboard ? opts.revealPanelForSession(sessionId) !== undefined : false;
      if (alreadyOpen) return;
      const loaded = await opts.selectSession(webview, sessionId, typed.cached === true && !fromDashboard);
      if (!loaded) return;
      webview.postMessage(loaded);
      if (fromDashboard) {
        if (!alreadyOpen) await revealSessionInChatPanel(webview, sessionId, loaded);
        return;
      }
      if (dashboardWebview && dashboardWebview !== webview) {
        const dashboardSessionId = (opts.surfaceState(dashboardWebview).currentSessionId || "").trim();
        if (dashboardSessionId !== sessionId) {
          opts.adoptSessionMessage(dashboardWebview, webview, loaded);
        }
      }
      return;
    }
    if (typed.type === "loadMoreSessions") {
      const repositoryId = String(typed.repositoryId || "").trim();
      const offset = Number(typed.offset);
      if (!repositoryId || !Number.isInteger(offset) || offset < 0) return;
      const base = opts.serverUrl();
      const scope = backendScopeId(base);
      const url = new URL(
        `/api/repositories/${encodeURIComponent(repositoryId)}/sessions`,
        base,
      );
      url.searchParams.set("offset", String(offset));
      try {
        const response = await opts.nodeFetch(url, { headers: opts.requestHeaders(webview) });
        if (scope !== backendScopeId(opts.serverUrl())) return;
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json() as { sessions?: unknown; has_more?: unknown };
        if (scope !== backendScopeId(opts.serverUrl())) return;
        webview.postMessage({
          type: "appendSessions",
          backendScope: scope,
          repositoryId,
          sessions: Array.isArray(payload.sessions) ? payload.sessions : [],
          hasMore: payload.has_more === true,
        });
      } catch (error) {
        if (scope !== backendScopeId(opts.serverUrl())) return;
        host().ui.error(`Could not load older sessions: ${describeError(error)}`);
        webview.postMessage({ type: "loadMoreFailed", backendScope: scope });
      }
      return;
    }
    if (typed.type === "searchSessions") {
      const query = String(typed.query || "");
      const base = opts.serverUrl();
      const scope = backendScopeId(base);
      const answer = (result: { sessions?: unknown; error?: string }) => {
        if (scope === backendScopeId(opts.serverUrl())) webview.postMessage({ type: "sessionSearchResults", query, ...result });
      };
      try {
        const response = await opts.nodeFetch(new URL("/api/sessions/search", base), {
          method: "POST",
          headers: { ...opts.requestHeaders(webview), "Content-Type": "application/json" },
          body: JSON.stringify({ query }),
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        answer(await response.json() as { sessions?: unknown });
      } catch (error) {
        answer({ error: `Could not search your chats: ${describeError(error)}` });
      }
      return;
    }
    if (typed.type === "addRepository") {
      await opts.addRepository(webview);
      return;
    }
    if (typed.type === "setRepositoryHidden") {
      const repositoryId = String(typed.repositoryId || "").trim();
      if (!repositoryId) return;
      const scope = backendScopeId(opts.serverUrl());
      const hidden = typed.hidden !== false;
      if (hidden) {
        const name = String(typed.name || "").trim() || "this repository";
        const choice = await host().ui.modal(
          "warn",
          `Remove ${name} from the sidebar?`,
          "Its chats are kept and the repository returns if you start a new chat in it.",
          "Remove",
        );
        if (choice !== "Remove") return;
      }
      if (scope !== backendScopeId(opts.serverUrl())) return;
      await opts.setRepositoryHidden(webview, repositoryId, hidden);
      return;
    }
    if (typed.type === "deleteRepository") {
      const repositoryId = String(typed.repositoryId || "").trim();
      if (!repositoryId) return;
      const base = opts.serverUrl();
      const scope = backendScopeId(base);
      const name = String(typed.name || "").trim() || "this workspace";
      const choice = await host().ui.modal(
        "warn",
        `Permanently delete TARS data for ${name}?`,
        "All TARS sessions and history for this workspace will be deleted. Your local checkout will not be deleted. This cannot be undone.",
        "Delete Permanently",
      );
      if (choice !== "Delete Permanently") return;
      if (scope !== backendScopeId(opts.serverUrl())) return;
      try {
        const response = await opts.nodeFetch(`${base}/api/repositories/${encodeURIComponent(repositoryId)}`, {
          method: "DELETE", headers: opts.requestHeaders(webview),
        });
        if (scope !== backendScopeId(opts.serverUrl())) return;
        if (!response.ok) throw new Error(`HTTP ${response.status}: ${(await response.text()).slice(0, 240)}`);
        const payload = await response.json() as { session_ids: string[]; repositories: unknown[] };
        if (scope !== backendScopeId(opts.serverUrl())) return;
        const sessionIds = payload.session_ids || [];
        let cacheError: unknown;
        try {
          await Promise.all(sessionIds.map(deleteSessionHistoryCache));
        } catch (error) {
          cacheError = error;
        }
        if (scope !== backendScopeId(opts.serverUrl())) return;
        opts.clearDeletedSessionState(sessionIds);
        forgetBackendRepository(repositoryId, sessionIds);
        const message = { type: "repositoryDeleted", backendScope: scope, repositoryId, sessionIds };
        const sessions = opts.getLastKnownSessions().filter(session => !sessionIds.includes(session.id));
        opts.broadcastToWebviews(message);
        opts.broadcastToWebviews({ type: "updateSessions", backendScope: scope, sessions, repositories: payload.repositories });
        if (cacheError) host().ui.error(`TARS data was deleted, but a local transcript cache could not be removed: ${String(cacheError)}`);
      } catch (error) {
        if (scope !== backendScopeId(opts.serverUrl())) return;
        host().ui.error(`Could not delete workspace: ${describeError(error)}`);
      }
      return;
    }
    if (typed.type === "showRepositoryTerminal") {
      const sessionId = String(typed.sessionId || opts.surfaceState(webview).currentSessionId || "").trim();
      if (sessionId) opts.toggleRepositoryTerminalForSession(sessionId);
      return;
    }
    if (typed.type === "openRepositoryFile") {
      const sessionId = String(typed.sessionId || opts.surfaceState(webview).currentSessionId || "").trim();
      if (sessionId) await openRepositoryFile(opts, sessionId);
      return;
    }
    if (typed.type === "exportSession") return opts.exportSession(webview, typed.sessionId as string);
    if (typed.type === "fetchSessionDebugLogs") {
      return opts.fetchSessionDebugLogs(
        webview,
        typed.sessionId as string,
        typeof typed.tailLines === "number" ? typed.tailLines : undefined,
      );
    }
    if (typed.type === "importSession") {
      const sessionId = await opts.importSession(webview);
      if (!sessionId) return;
      await opts.openTarsPanel({ pinnedSessionId: sessionId, initializePinnedSession: true });
      host().ui.info("Session imported");
      return;
    }
    if (typed.type === "deleteSession") {
      const sessionId = String(typed.sessionId || "").trim();
      if (!sessionId) return;
      const scope = backendScopeId(opts.serverUrl());
      const title = sessionTitle(sessionId, typed.title);
      const choice = await host().ui.modal(
        "warn",
        `Delete session "${title}"?`,
        "This permanently removes the session and its history.",
        "Delete",
      );
      if (choice === "Delete" && scope === backendScopeId(opts.serverUrl())) {
        await opts.deleteSession(webview, sessionId);
        if (scope === backendScopeId(opts.serverUrl())) await opts.syncChatPanel(webview);
      }
      return;
    }
    if (typed.type === "requestRenameSession") return opts.requestRenameSession(webview, typed.sessionId as string, sessionTitle(typed.sessionId, typed.currentTitle));
    if (typed.type === "renameSession") return opts.renameSession(webview, typed.sessionId as string, typed.title as string);
    if (typed.type === "requestSkillImprovementReview") {
      // The Tasks tab asks for the chat it shows, which is open.
      const sessionId = String(typed.sessionId || "").trim();
      opts.revealPanelForSession(sessionId)?.postMessage({ type: "sendPrompt", sessionId, text: SKILL_IMPROVEMENT_REVIEW_PROMPT });
      return;
    }
    if (typed.type === "applyCode") return applyCode(opts, webview, typed);
    if (typed.type === "openFileAtLine") return openFileAtLine(opts, webview, typed);
    if (typed.type === "openPath") return openPath(opts, webview, typed);
    if (typed.type === "copyTurnId") {
      const turnUid = String(typed.turnUid || "").trim();
      if (turnUid) await host().writeClipboard(turnUid);
      return;
    }
    if (typed.type === "copySessionId") {
      const sessionId = String((typed as { sessionId?: string }).sessionId || "").trim()
        || opts.surfaceState(webview).currentSessionId || "";
      if (sessionId) {
        await host().writeClipboard(sessionId);
        webview.postMessage({ type: "sessionIdCopied" });
      }
      return;
    }
    if (typed.type === "copyText") {
      const text = String((typed as { text?: string }).text || "");
      if (text) await host().writeClipboard(text);
      return;
    }
  }

  return { startSession, handleWebviewMessage };
}
