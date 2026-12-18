import * as vscode from "vscode";
import { deleteSessionHistoryCache } from "./sessionHistoryCache";
import { forgetBackendRepository } from "./repositoryContext";
import { backendScopeId, matchingLegacyBackendScope } from "./backendSessionScope";

import {
  applyCode,
  openFileAtLine,
  openPath,
  openRepositoryFile,
  repositoryPathForWebview,
} from "./webviewRepositoryActions";
import { createPullRequestReviewActions } from "./pullRequestReviewActions";
import { pickSessionModel } from "./sessionModelSelection";
import { handleChatResourceMessage } from "./webviewChatResources";
import { createRequestInspectorController } from "./requestInspectorController";
import { approvalDecision } from "./chatRetryQueue";
import type {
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
  const pullRequestActions = createPullRequestReviewActions(opts);
  const requestInspector = createRequestInspectorController(opts);

  async function sendAgentPrompt(webview: vscode.Webview, sessionId: string, prompt: string): Promise<void> {
    webview.postMessage({ type: "userMessage", sessionId, text: prompt });
    await opts.handleChat(webview, prompt);
  }

  async function revealSessionInChatPanel(
    source: vscode.Webview,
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

  async function handleNewSession(
    webview: vscode.Webview,
    repositoryId?: string,
    repositoryPathHint?: string,
  ): Promise<void> {
    const scope = backendScopeId(opts.serverUrl());
    const model = await pickSessionModel("Choose a model for the new TARS session", {
      fetch: opts.nodeFetch, serverUrl: opts.serverUrl,
      requestHeaders: () => opts.providerHeaders(webview),
      authHeaders: () => opts.requestHeaders(webview),
      configureQwen: opts.configureQwen,
    });
    if (!model || scope !== backendScopeId(opts.serverUrl())) {
      return;
    }
    if (repositoryId && repositoryPathHint) {
      opts.registerBackendRepository(repositoryId, repositoryPathHint);
    }
    const repositoryPath = repositoryId ? opts.repositoryPathForId(repositoryId) : undefined;
    if (repositoryId && !repositoryPath) {
      vscode.window.showWarningMessage(
        "tars-chat: this repository has no checkout on this machine. Use \u201c+ Add repository\u201d to point TARS at your local clone.",
      );
      return;
    }
    const dashboardWebview = opts.getDashboardWebview();
    if (dashboardWebview !== undefined && webview === dashboardWebview) {
      const sidebarMessage = await opts.newSession(webview, repositoryPath, model);
      if (!sidebarMessage || scope !== backendScopeId(opts.serverUrl())) {
        return;
      }
      const sessionId = String(sidebarMessage.sessionId || "").trim();
      if (!sessionId) {
        return;
      }
      void (async () => {
        await opts.openTarsPanel({ pinnedSessionId: sessionId });
        if (scope !== backendScopeId(opts.serverUrl())) return;
        const chatWebview = opts.getChatPanelWebview();
        if (!chatWebview) {
          return;
        }
        opts.stopWatchStream(chatWebview);
        opts.setSurfaceSession(chatWebview, sessionId);
        opts.setLastKnownHistoryLength(chatWebview, 0);
        opts.setWatchResumeCursor(chatWebview, null);
        chatWebview.postMessage(sidebarMessage);
        opts.startWatchStream(chatWebview);
      })();
      return;
    }

    const sessionMessage = await opts.newSession(webview, repositoryPath, model);
    if (!sessionMessage || scope !== backendScopeId(opts.serverUrl())) {
      return;
    }
    await opts.syncChatPanel(webview);
    if (scope !== backendScopeId(opts.serverUrl())) return;
    await opts.syncDashboardSessionFromChatWebview(webview);
  }

  async function handleWebviewMessage(webview: vscode.Webview, msg: unknown): Promise<void> {
    if (!msg || typeof msg !== "object") {
      return;
    }
    const typed = msg as Record<string, unknown>;

    if (typed.type === "resolveBackendScopeCompatibility") {
      if (typeof typed.requestId !== "number" || !Number.isSafeInteger(typed.requestId) ||
          typeof typed.backendScope !== "string") return;
      const reply = {
        type: "backendScopeCompatibility", requestId: typed.requestId,
        backendScope: typed.backendScope,
      };
      try {
        const url = opts.serverUrl();
        if (typed.backendScope !== backendScopeId(url)) {
          webview.postMessage({ ...reply, status: "stale" });
          return;
        }
        const legacy = matchingLegacyBackendScope(url, typed.storedScopes);
        // Keep the reply tied to the active backend, not merely the requested URL.
        if (typed.backendScope !== backendScopeId(opts.serverUrl())) {
          webview.postMessage({ ...reply, status: "stale" });
          return;
        }
        webview.postMessage({
          ...reply, status: "ok",
          ...(legacy ? { legacyBackendScope: legacy } : {}),
        });
      } catch (error) {
        webview.postMessage({ ...reply, status: "error" });
      }
      return;
    }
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
    if (typed.type === "openEditorChat") {
      await opts.openTarsPanel();
      return;
    }
    if (typed.type === "chat") {
      await opts.handleChat(
        webview,
        typed.text as string,
        typed.files as import("./chatStreamController").FileAttachment[] | undefined,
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
      const confirm = await vscode.window.showWarningMessage(
        "Changing models keeps this chat history, but the next response must replay local context instead of continuing the previous model's response chain. Change only when the session is idle.",
        { modal: true }, "Change model",
      );
      if (confirm !== "Change model" || scope !== backendScopeId(opts.serverUrl()) ||
          opts.surfaceState(webview).currentSessionId !== sessionId) return;
      try {
        const providerHeaders = await opts.providerHeaders(webview);
        if (scope !== backendScopeId(opts.serverUrl())) return;
        const response = await opts.nodeFetch(`${opts.serverUrl()}/api/sessions/${encodeURIComponent(sessionId)}/model`, {
          method: "POST",
          headers: { "Content-Type": "application/json", ...providerHeaders },
          body: JSON.stringify({ model }),
          redirect: "error",
        });
        if (scope !== backendScopeId(opts.serverUrl())) return;
        if (!response.ok) {
          const body = await response.text().catch(() => "");
          throw new Error(`HTTP ${response.status} ${body.slice(0, 240)}`);
        }
        const payload = await response.json() as { ok?: unknown; session_id?: unknown; model?: unknown };
        if (scope !== backendScopeId(opts.serverUrl())) return;
        if (payload.ok !== true || payload.session_id !== sessionId || payload.model !== model) {
          throw new Error("Backend did not confirm the selected model for this session");
        }
        opts.broadcastToWebviews({ type: "modelUpdate", sessionId, sessionModel: model, activeModel: { model, display_name: model.split("/").pop() } });
      } catch (err) {
        vscode.window.showErrorMessage(`tars-chat: could not change model: ${String(err)}`);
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
        typed.files as import("./chatStreamController").FileAttachment[] | undefined,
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
    if (typed.type === "newSessionMenu") {
      const repositoryId = String(typed.repositoryId || "").trim() || undefined;
      const repositoryPath = String(typed.repositoryPath || "").trim() || undefined;
      await handleNewSession(webview, repositoryId, repositoryPath);
      return;
    }
    if (typed.type === "newSession") {
      await handleNewSession(
        webview,
        String(typed.repositoryId || "").trim() || undefined,
        String(typed.repositoryPath || "").trim() || undefined,
      );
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
        vscode.window.showErrorMessage(`tars-chat: could not load older sessions: ${String(error)}`);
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
        const choice = await vscode.window.showWarningMessage(
          `Remove ${name} from the sidebar?`,
          { modal: true, detail: "Its chats are kept and the repository returns if you start a new chat in it." },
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
      const choice = await vscode.window.showWarningMessage(
        `Permanently delete TARS data for ${name}?`,
        { modal: true, detail: "All TARS sessions and history for this workspace will be deleted. Your local checkout will not be deleted. This cannot be undone." },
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
        if (cacheError) vscode.window.showErrorMessage(`TARS data was deleted, but a local transcript cache could not be removed: ${String(cacheError)}`);
      } catch (error) {
        if (scope !== backendScopeId(opts.serverUrl())) return;
        vscode.window.showErrorMessage(`tars-chat: could not delete workspace: ${String(error)}`);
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
      await opts.importSession(webview);
      await opts.syncChatPanel(webview);
      return;
    }
    if (typed.type === "deleteSession") {
      const sessionId = String(typed.sessionId || "").trim();
      if (!sessionId) return;
      const scope = backendScopeId(opts.serverUrl());
      const title = String(typed.title || "").trim() || "Untitled";
      const choice = await vscode.window.showWarningMessage(
        `Delete session "${title}"?`,
        { modal: true, detail: "This permanently removes the session and its history." },
        "Delete",
      );
      if (choice === "Delete" && scope === backendScopeId(opts.serverUrl())) {
        await opts.deleteSession(webview, sessionId);
        if (scope === backendScopeId(opts.serverUrl())) await opts.syncChatPanel(webview);
      }
      return;
    }
    if (typed.type === "requestRenameSession") return opts.requestRenameSession(webview, typed.sessionId as string, typed.currentTitle as string | undefined);
    if (typed.type === "renameSession") return opts.renameSession(webview, typed.sessionId as string, typed.title as string);
    if (typed.type === "requestSkillImprovementReview") {
      const requestedSessionId = String(typed.sessionId || "").trim();
      await opts.openTarsPanel(requestedSessionId ? { pinnedSessionId: requestedSessionId } : undefined);
      const chatWebview = opts.getChatPanelWebview();
      if (!chatWebview) return;
      if (requestedSessionId) {
        const loaded = await opts.selectSession(chatWebview, requestedSessionId);
        if (!loaded || String((loaded as { sessionId?: string }).sessionId || "").trim() !== requestedSessionId) {
          const warning = `Could not start Improve for session ${requestedSessionId} in this workspace. Open the session's workspace and try again.`;
          chatWebview.postMessage({ type: "chatError", sessionId: requestedSessionId, text: warning });
          void vscode.window.showWarningMessage(warning);
          await opts.syncDashboardSessionFromChatWebview(chatWebview, requestedSessionId);
          return;
        }
        chatWebview.postMessage(loaded);
      }
      await sendAgentPrompt(
        chatWebview,
        requestedSessionId || opts.surfaceState(chatWebview).currentSessionId || "",
        SKILL_IMPROVEMENT_REVIEW_PROMPT,
      );
      await opts.syncDashboardSessionFromChatWebview(chatWebview, requestedSessionId || undefined);
      return;
    }
    if (typed.type === "applyCode") return applyCode(opts, webview, typed);
    if (typed.type === "openFileAtLine") return openFileAtLine(opts, webview, typed);
    if (typed.type === "openPath") return openPath(opts, webview, typed);
    if (typed.type === "copyTurnId") {
      const turnUid = String(typed.turnUid || "").trim();
      if (turnUid) await vscode.env.clipboard.writeText(turnUid);
      return;
    }
    if (typed.type === "copySessionId") {
      const sessionId = String((typed as { sessionId?: string }).sessionId || "").trim()
        || opts.surfaceState(webview).currentSessionId || "";
      if (sessionId) {
        await vscode.env.clipboard.writeText(sessionId);
        webview.postMessage({ type: "sessionIdCopied" });
      }
      return;
    }
    if (typed.type === "copyText") {
      const text = String((typed as { text?: string }).text || "");
      if (text) await vscode.env.clipboard.writeText(text);
      return;
    }
    if (typed.type === "checkPasteContext") {
      const pastedText = typed.text as string;
      const lastCopyContext = opts.getLastCopyContext();
      if (lastCopyContext && lastCopyContext.text === pastedText && Date.now() - lastCopyContext.timestamp < 60_000) {
        const workspaceRoot = repositoryPathForWebview(opts, webview);
        const context = { ...lastCopyContext };
        if (context.filePath && workspaceRoot && context.filePath.startsWith(workspaceRoot)) {
          context.filePath = context.filePath.slice(workspaceRoot.length + 1);
        }
        webview.postMessage({ type: "pasteContext", context });
      } else {
        webview.postMessage({ type: "pasteContext", context: null });
      }
    }
  }

  return { handleWebviewMessage };
}
