import * as vscode from "vscode";

import type { SessionStatePayload, SessionSummary } from "./sessionMessages";
import { createLatestRequestCoordinator } from "./latestRequestCoordinator";
import { loadSessionHistoryCache, reconcileHistoryPayload, saveSessionHistoryCache } from "./sessionHistoryCache";
import { markWatchTerminalsDeliveredFromHistory, type SurfaceState } from "./watchState";
import { backendScopeId } from "./backendSessionScope";
import { closeExtensionBrowserSessions } from "./browserSession";

export interface SessionControllerOptions {
  stopWatchStream: (webview?: vscode.Webview) => void;
  setSurfaceSession: (webview: vscode.Webview, sessionId: string) => void;
  surfaceState: (webview: vscode.Webview) => SurfaceState;
  setWatchResumeCursor: (webview: vscode.Webview, snapshot?: SessionStatePayload["live_stream"] | null) => void;
  startWatchStream: (webview: vscode.Webview) => void;
  getLastKnownSessions: () => SessionSummary[];
  setLastKnownSessions: (sessions: SessionSummary[]) => void;
  emptyLoadSessionMessage: (sessionId: string, sessions: SessionSummary[], preserveProgress?: boolean) => Record<string, unknown>;
  buildLoadSessionMessage: (sessionId: string, state: SessionStatePayload, preserveProgress?: boolean) => Record<string, unknown>;
  serverUrl: () => string;
  repositoryPathForSession: (sessionId: string) => string | undefined;
  repositoryIdentityForSession: (sessionId: string) => { id: string; path: string } | undefined;
  ensureSessionRepository: (sessionId: string) => string | undefined;
  hydrateSessionRepository: (sessionId: string | undefined, repositoryPath: string | undefined) => void;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: vscode.Webview) => Record<string, string>;
  providerHeaders: (webview: vscode.Webview) => Promise<Record<string, string>>;
  updateCookie: (res: Response, webview?: vscode.Webview) => void;
  tarsDiagLine: (line: string) => void;
  initPanel: (webview: vscode.Webview, background?: boolean) => Promise<void>;
  broadcastToWebviews: (message: Record<string, unknown>) => void;
}

export interface SessionController {
  newSession(webview: vscode.Webview, repositoryPath?: string, model?: string): Promise<Record<string, unknown> | undefined>;
  selectSession(webview: vscode.Webview, sessionId: string, restoredFromDom?: boolean): Promise<Record<string, unknown> | undefined>;
  adoptSessionMessage(target: vscode.Webview, source: vscode.Webview, loadMessage: Record<string, unknown>): void;
  exportSession(webview: vscode.Webview, sessionId: string): Promise<void>;
  fetchSessionDebugLogs(webview: vscode.Webview, sessionId: string, tailLines?: number): Promise<void>;
  importSession(webview: vscode.Webview): Promise<void>;
  deleteSession(webview: vscode.Webview, sessionId: string): Promise<void>;
  requestRenameSession(webview: vscode.Webview, sessionId: string, currentTitle?: string): Promise<void>;
  renameSession(webview: vscode.Webview, sessionId: string, title: string): Promise<void>;
}

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

export function createSessionController(opts: SessionControllerOptions): SessionController {
  const selections = createLatestRequestCoordinator<vscode.Webview, string>(10_000);
  let newSessionRequestCount = 0;
  const selectionGenerations = new Map<vscode.Webview, number>();

  function beginSelectionGeneration(webview: vscode.Webview): number {
    const generation = (selectionGenerations.get(webview) || 0) + 1;
    selectionGenerations.set(webview, generation);
    return generation;
  }

  function isCurrentSelectionGeneration(webview: vscode.Webview, generation: number): boolean {
    return selectionGenerations.get(webview) === generation;
  }

  async function newSession(webview: vscode.Webview, repositoryPath?: string, model?: string): Promise<Record<string, unknown> | undefined> {
    selectionGenerations.set(webview, (selectionGenerations.get(webview) || 0) + 1);
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    let created: {
      response: Response; sessionId: string; history: SessionStatePayload["history"];
      model: string;
    } | undefined;
    try {
      created = await selections.run(webview, `new-session-${++newSessionRequestCount}`, async signal => {
        const providerHeaders = await opts.providerHeaders(webview);
        if (signal.aborted || scope !== backendScopeId(opts.serverUrl())) return;
        const response = await opts.nodeFetch(`${base}/api/sessions/new`, {
          method: "POST",
          headers: { "Content-Type": "application/json", ...providerHeaders },
          body: JSON.stringify({ workspace_dir: repositoryPath || undefined, model: model || undefined }),
          redirect: "error",
          signal,
        });
        type NewSessionPayload = {
          session_id?: unknown; error_type?: unknown; error?: unknown; model?: unknown;
          history?: SessionStatePayload["history"];
        };
        const text = await response.text();
        let payload: NewSessionPayload;
        try {
          payload = JSON.parse(text) as NewSessionPayload;
        } catch {
          throw new Error(`Could not create a new session: HTTP ${response.status} ${text.slice(0, 400)}`);
        }
        const readinessFailed = response.status === 503 && payload.error_type === "model_readiness_failed";
        if (!response.ok && !readinessFailed) {
          throw new Error(`Could not create a new session: HTTP ${response.status} ${String(payload.error || "").slice(0, 400)}`);
        }
        const sessionId = typeof payload.session_id === "string" ? payload.session_id.trim() : "";
        if (!sessionId) {
          throw new Error("TARS did not return an id for the new session.");
        }
        if (readinessFailed && !Array.isArray(payload.history)) {
          throw new Error("TARS did not return diagnostic history for the failed readiness probe.");
        }
        return {
          response, sessionId, history: readinessFailed ? payload.history || [] : [],
          model: typeof payload.model === "string" ? payload.model : "",
        };
      }, 45_000); // The backend readiness probe has a 30-second provider timeout.
    } catch (err) {
      if (scope !== backendScopeId(opts.serverUrl())) return;
      if (isAbortError(err)) {
        opts.tarsDiagLine("new session request aborted after waiting for the backend");
        webview.postMessage({
          type: "chatError",
          text: "TARS timed out creating a new session. The backend may still be busy; try again in a moment.",
        });
        return;
      }
      throw err;
    }
    if (!created) {
      return;
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;
    const { response, sessionId: newId } = created;
    opts.updateCookie(response, webview);
    opts.stopWatchStream(webview);
    if (repositoryPath) {
      opts.hydrateSessionRepository(newId, repositoryPath);
    } else {
      opts.ensureSessionRepository(newId);
    }
    opts.setSurfaceSession(webview, newId);
    opts.surfaceState(webview).lastConfirmedSessionId = newId;
    opts.surfaceState(webview).lastKnownHistoryLength = created.history?.length || 0;
    opts.setWatchResumeCursor(webview, null);
    const repository = opts.repositoryIdentityForSession(newId);
    const msg = {
      ...opts.emptyLoadSessionMessage(newId, opts.getLastKnownSessions()),
      newSession: true,
      history: created.history,
      sessionModel: created.model,
      workingDir: repository?.path || "",
      repositoryId: repository?.id || "",
    };
    webview.postMessage(msg);
    webview.postMessage({ type: "backendStatus", online: true });
    opts.startWatchStream(webview);
    return msg;
  }

  async function restoreConfirmedSession(
    webview: vscode.Webview,
    pendingSessionId: string,
    confirmedSessionId: string,
  ): Promise<void> {
    // A newer request can cancel this selection after the optimistic bind. Only
    // roll back when that bind is still active; a successful newer request owns
    // the surface and must not be overwritten by this stale selection.
    if (!confirmedSessionId || opts.surfaceState(webview).currentSessionId !== pendingSessionId) {
      return;
    }
    opts.setSurfaceSession(webview, confirmedSessionId);
    await opts.initPanel(webview);
  }

  async function selectSession(webview: vscode.Webview, sessionId: string, restoredFromDom = false): Promise<Record<string, unknown> | undefined> {
    const selectionGenerationAtStart = beginSelectionGeneration(webview);
    const surface = opts.surfaceState(webview);
    const confirmedSessionId = (surface.lastConfirmedSessionId || "").trim();
    const base = opts.serverUrl();
    const scope = backendScopeId(base);

    // Bind the surface to the tab the webview already switched to before awaiting
    // the backend. handleChat and cancelChat read surfaceState.currentSessionId,
    // so without this a Send or Stop on the visible tab during the select round
    // trip would target the previous session and could cancel a live turn there.
    // A superseded request resolves undefined below; a failure rebinds the last
    // confirmed session (not an intermediate optimistic bind) and resyncs.
    opts.setSurfaceSession(webview, sessionId);
    opts.stopWatchStream(webview);

    try {
      const selection = await selections.run(webview, sessionId, async signal => {
        // Register before waiting on local storage so this selection cannot
        // supersede a newer selection or new-session request after the cache resolves.
        const cachedHistory = await loadSessionHistoryCache(sessionId);
        if (signal.aborted || scope !== backendScopeId(opts.serverUrl())) {
          return;
        }
        if (cachedHistory && !restoredFromDom) {
          // Display the durable transcript immediately. The request below still
          // reconciles it with backend-owned session state and any new turns.
          webview.postMessage(opts.buildLoadSessionMessage(sessionId, {
            session_id: sessionId,
            sessions: opts.getLastKnownSessions(),
            history: cachedHistory.history,
          }));
        }
        const res = await opts.nodeFetch(`${base}/api/sessions/select`, {
          method: "POST",
          headers: { "Content-Type": "application/json", ...opts.requestHeaders(webview) },
          body: JSON.stringify({
            id: sessionId,
            known_history_length: cachedHistory?.historyLength,
            known_history_fingerprint: cachedHistory?.fingerprint,
          }),
          signal,
        });
        if (!res.ok) {
          const errBody = await res.text().catch(() => "");
          throw new Error(`HTTP ${res.status} ${errBody.slice(0, 400)}`);
        }
        return { res, statePayload: await res.json() as SessionStatePayload, cachedHistory };
      });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      if (!selection || !isCurrentSelectionGeneration(webview, selectionGenerationAtStart)) {
        // A newer selection or new-session request owns the surface. Do not let
        // this request's reconciliation or rollback overwrite it.
        if (!selection && isCurrentSelectionGeneration(webview, selectionGenerationAtStart)) {
          await restoreConfirmedSession(webview, sessionId, confirmedSessionId);
        }
        return;
      }

      const { res, statePayload, cachedHistory } = selection;
      opts.updateCookie(res, webview);
      const selectedId = String(statePayload.session_id || sessionId);
      const liveStream = statePayload.live_stream || null;
      const reconciled = reconcileHistoryPayload(statePayload, cachedHistory);
      statePayload.history = reconciled.history;
      statePayload.history_fingerprint = reconciled.entry?.fingerprint;
      if (reconciled.entry) {
        void saveSessionHistoryCache(selectedId, reconciled.entry);
      }
      if (scope !== backendScopeId(opts.serverUrl()) || !isCurrentSelectionGeneration(webview, selectionGenerationAtStart)) {
        return;
      }
      opts.hydrateSessionRepository(selectedId, statePayload.working_dir);
      opts.setSurfaceSession(webview, selectedId);
      const nextSurface = opts.surfaceState(webview);
      nextSurface.lastConfirmedSessionId = selectedId;
      nextSurface.lastKnownHistoryLength = reconciled.history.length;
      markWatchTerminalsDeliveredFromHistory(nextSurface, selectedId, statePayload.history);
      opts.setLastKnownSessions(Array.isArray(statePayload.sessions) ? statePayload.sessions : []);
      opts.setWatchResumeCursor(webview, liveStream);
      webview.postMessage({ type: "backendStatus", online: true });
      opts.startWatchStream(webview);
      return opts.buildLoadSessionMessage(selectedId, statePayload);
    } catch (err) {
      if (scope !== backendScopeId(opts.serverUrl()) || !isCurrentSelectionGeneration(webview, selectionGenerationAtStart)) {
        return;
      }
      opts.tarsDiagLine(
        `selectSession: kept session ${confirmedSessionId || "(none)"} after ${sessionId} failed: ${String(err)}`,
      );
      const text = isAbortError(err)
        ? `Opening session ${sessionId} timed out.`
        : `Could not open session ${sessionId}: ${String(err)}`.slice(0, 600);
      // Sidebar selections may fail before a chat panel exists to show chatError.
      void vscode.window.showErrorMessage(text);
      // The optimistic bind above rewrote cookie and last-session persistence to
      // the pending id. previous surface ids can themselves be unconfirmed
      // optimistic binds from a rapid A→B→C sequence, so restore the last
      // session that actually completed select/init/new. The current-session
      // guard prevents a newer successful request from being overwritten.
      await restoreConfirmedSession(webview, sessionId, confirmedSessionId);
      webview.postMessage({
        type: "chatError",
        sessionId,
        text,
      });
      return;
    }
  }

  /** Point a second surface at a session another surface already fetched, without re-hitting the server. */
  function adoptSessionMessage(
    target: vscode.Webview,
    source: vscode.Webview,
    loadMessage: Record<string, unknown>,
  ): void {
    if (loadMessage.backendScope !== backendScopeId(opts.serverUrl())) return;
    const selectedId = String(loadMessage.sessionId || "");
    if (!selectedId) {
      return;
    }
    selections.cancel(target);
    opts.stopWatchStream(target);
    const history = (Array.isArray(loadMessage.history)
      ? loadMessage.history
      : []) as NonNullable<SessionStatePayload["history"]>;
    opts.setSurfaceSession(target, selectedId);
    const targetState = opts.surfaceState(target);
    targetState.lastConfirmedSessionId = selectedId;
    targetState.sessionCookie = opts.surfaceState(source).sessionCookie;
    targetState.lastKnownHistoryLength = history.length;
    markWatchTerminalsDeliveredFromHistory(targetState, selectedId, history);
    opts.setWatchResumeCursor(
      target,
      (loadMessage.liveStream as SessionStatePayload["live_stream"]) || null,
    );
    target.postMessage({ type: "backendStatus", online: true });
    target.postMessage(loadMessage);
    opts.startWatchStream(target);
  }

  async function exportSession(_webview: vscode.Webview, sessionId: string): Promise<void> {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const res = await opts.nodeFetch(`${base}/api/sessions/export/${sessionId}`, { headers: opts.requestHeaders() });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    const data = await res.json() as Record<string, unknown>;
    const content = JSON.stringify(data, null, 2);
    const title = String(data.title || "session").replace(/[^a-zA-Z0-9_-]/g, "_").substring(0, 40);
    const uri = await vscode.window.showSaveDialog({
      defaultUri: vscode.Uri.file(`tars-session-${title}.json`),
      filters: { "JSON": ["json"] },
    });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (uri) {
      await vscode.workspace.fs.writeFile(uri, Buffer.from(content, "utf-8"));
      vscode.window.showInformationMessage(`Session exported to ${uri.fsPath}`);
    }
  }

  async function fetchSessionDebugLogs(webview: vscode.Webview, sessionId: string, tailLines?: number): Promise<void> {
    if (!sessionId) {
      vscode.window.showWarningMessage("tars-chat: no session id selected to fetch logs for");
      return;
    }
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const lines = typeof tailLines === "number" ? Math.max(10, Math.min(tailLines, 5000)) : 800;
    const url = `${base}/api/sessions/logs/${encodeURIComponent(sessionId)}?tail_lines=${lines}`;
    try {
      const res = await opts.nodeFetch(url, { signal: AbortSignal.timeout(15000), headers: opts.requestHeaders(webview) });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(res, webview);
      if (!res.ok) {
        const body = await res.text().catch(() => "");
        vscode.window.showWarningMessage(`Failed to fetch logs: HTTP ${res.status} ${body.slice(0, 200)}`);
        return;
      }
      const payload = await res.json() as { ok?: boolean; session_id?: string; session_title?: string; log_path?: string; lines?: string[] };
      if (scope !== backendScopeId(opts.serverUrl())) return;
      const header = `# Session logs for ${sessionId}\n\nTitle: ${payload.session_title || ""}\nLog path: ${payload.log_path || ""}\n\n`;
      const content = header + (Array.isArray(payload.lines) ? payload.lines.join("\n") : String(payload.lines || ""));
      const doc = await vscode.workspace.openTextDocument({ content, language: "markdown" });
      await vscode.window.showTextDocument(doc, { preview: false });
    } catch (err) {
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.tarsDiagLine(`fetchSessionDebugLogs failed: ${String(err)}`);
      vscode.window.showWarningMessage(`tars-chat: could not fetch logs: ${String(err)}`);
    }
  }

  async function importSession(webview: vscode.Webview): Promise<void> {
    const uris = await vscode.window.showOpenDialog({
      canSelectMany: false,
      filters: { "JSON": ["json"] },
      openLabel: "Import Session",
    });
    if (!uris || uris.length === 0) {
      return;
    }
    const raw = await vscode.workspace.fs.readFile(uris[0]);
    const data = JSON.parse(Buffer.from(raw).toString("utf-8"));
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const res = await opts.nodeFetch(`${base}/api/sessions/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...opts.requestHeaders(webview) },
      body: JSON.stringify(data),
    });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    opts.updateCookie(res, webview);
    const result = await res.json() as { session_id?: string };
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (result.session_id) {
      opts.setSurfaceSession(webview, result.session_id);
      opts.surfaceState(webview).lastConfirmedSessionId = result.session_id;
    }
    await opts.initPanel(webview);
    vscode.window.showInformationMessage("Session imported");
  }

  async function deleteSession(webview: vscode.Webview, sessionId: string): Promise<void> {
    opts.stopWatchStream(webview);
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const response = await opts.nodeFetch(`${base}/api/sessions/${sessionId}`, {
      method: "DELETE",
      headers: opts.requestHeaders(webview),
    });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    closeExtensionBrowserSessions(sessionId);
    opts.setLastKnownSessions(
      opts.getLastKnownSessions().filter(session => session.id !== sessionId),
    );
    opts.broadcastToWebviews({ type: "sessionDeleted", backendScope: scope, sessionId });
    await opts.initPanel(webview);
  }

  async function requestRenameSession(webview: vscode.Webview, sessionId: string, currentTitle?: string): Promise<void> {
    const scope = backendScopeId(opts.serverUrl());
    const trimmedSessionId = (sessionId || "").trim();
    if (!trimmedSessionId) {
      vscode.window.showWarningMessage("tars-chat: select a session before renaming.");
      return;
    }

    const nextTitle = await vscode.window.showInputBox({
      title: "Rename session",
      prompt: "Enter a new title for this session",
      value: (currentTitle || "Untitled").trim() || "Untitled",
      ignoreFocusOut: true,
      validateInput: (value) => {
        if (!value.trim()) {
          return "Session title cannot be empty.";
        }
        return null;
      },
    });
    if (nextTitle === undefined) {
      return;
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;

    const trimmedTitle = nextTitle.trim();
    if (!trimmedTitle) {
      return;
    }

    await renameSession(webview, trimmedSessionId, trimmedTitle);
  }

  async function renameSession(webview: vscode.Webview, sessionId: string, title: string): Promise<void> {
    const trimmedTitle = (title || "").trim();
    const trimmedSessionId = (sessionId || "").trim();
    if (!trimmedTitle || !trimmedSessionId) {
      return;
    }

    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const wsDir = opts.repositoryPathForSession(trimmedSessionId);
    const res = await opts.nodeFetch(`${base}/api/sessions/${encodeURIComponent(trimmedSessionId)}/title`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json", ...opts.requestHeaders(webview) },
      body: JSON.stringify({ title: trimmedTitle, workspace_dir: wsDir || undefined }),
    });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    opts.updateCookie(res, webview);
    if (!res.ok) {
      const errBody = await res.text().catch(() => "");
      vscode.window.showWarningMessage(`Failed to rename session: HTTP ${res.status} ${errBody.slice(0, 160)}`);
      return;
    }

    const result = await res.json() as {
      ok?: boolean;
      session_id?: string;
      sessions?: Array<{ id: string; title: string; updated_at: string }>;
    };
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (Array.isArray(result.sessions)) {
      opts.setLastKnownSessions(result.sessions);
    }

    const selectedSessionId = String(result.session_id || trimmedSessionId);
    opts.broadcastToWebviews({ type: "updateSessions", backendScope: scope, sessionId: selectedSessionId, sessions: opts.getLastKnownSessions() });
    if (opts.surfaceState(webview).currentSessionId === selectedSessionId) {
      const updated = await selectSession(webview, selectedSessionId);
      if (updated) {
        webview.postMessage(updated);
      }
    }
  }

  return {
    newSession,
    selectSession,
    adoptSessionMessage,
    exportSession,
    fetchSessionDebugLogs,
    importSession,
    deleteSession,
    requestRenameSession,
    renameSession,
  };
}
