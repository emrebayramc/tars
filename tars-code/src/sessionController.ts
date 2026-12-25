import * as fs from "fs";

import { describeError } from "./backendConfig";
import { host, type ChatSurface } from "./host";

import type { SessionStatePayload, SessionSummary } from "./sessionMessages";
import { createLatestRequestCoordinator } from "./latestRequestCoordinator";
import { loadSessionHistoryCache, reconcileHistoryPayload, saveSessionHistoryCache } from "./sessionHistoryCache";
import { markWatchTerminalsDeliveredFromHistory, type SurfaceState } from "./watchState";
import { backendScopeId } from "./backendSessionScope";

export interface SessionControllerOptions {
  stopWatchStream: (webview?: ChatSurface) => void;
  setSurfaceSession: (webview: ChatSurface, sessionId: string) => void;
  surfaceState: (webview: ChatSurface) => SurfaceState;
  setWatchResumeCursor: (webview: ChatSurface, snapshot?: SessionStatePayload["live_stream"] | null) => void;
  startWatchStream: (webview: ChatSurface) => void;
  getLastKnownSessions: () => SessionSummary[];
  setLastKnownSessions: (sessions: SessionSummary[]) => void;
  emptyLoadSessionMessage: (sessionId: string, sessions: SessionSummary[], preserveProgress?: boolean) => Record<string, unknown>;
  buildLoadSessionMessage: (sessionId: string, state: SessionStatePayload, preserveProgress?: boolean) => Record<string, unknown>;
  serverUrl: () => string;
  repositoryPathForSession: (sessionId: string) => string | undefined;
  repositoryIdentityForSession: (sessionId: string) => { id: string; path: string } | undefined;
  hydrateSessionRepository: (sessionId: string | undefined, repositoryPath: string | undefined) => void;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  providerHeaders: (webview: ChatSurface) => Promise<Record<string, string>>;
  updateCookie: (res: Response, webview?: ChatSurface) => void;
  tarsDiagLine: (line: string) => void;
  initPanel: (webview: ChatSurface, background?: boolean) => Promise<void>;
  clearDeletedSessionState: (sessionIds: string[]) => void;
  broadcastToWebviews: (message: Record<string, unknown>) => void;
}

export interface SessionController {
  newSession(webview: ChatSurface, repositoryPath?: string, model?: string): Promise<Record<string, unknown> | undefined>;
  selectSession(webview: ChatSurface, sessionId: string, restoredFromDom?: boolean): Promise<Record<string, unknown> | undefined>;
  adoptSessionMessage(target: ChatSurface, source: ChatSurface, loadMessage: Record<string, unknown>): void;
  exportSession(webview: ChatSurface, sessionId: string): Promise<void>;
  fetchSessionDebugLogs(webview: ChatSurface, sessionId: string, tailLines?: number): Promise<void>;
  importSession(webview: ChatSurface): Promise<void>;
  deleteSession(webview: ChatSurface, sessionId: string): Promise<void>;
  requestRenameSession(webview: ChatSurface, sessionId: string, currentTitle?: string): Promise<void>;
  renameSession(webview: ChatSurface, sessionId: string, title: string): Promise<void>;
}

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

export function createSessionController(opts: SessionControllerOptions): SessionController {
  const selections = createLatestRequestCoordinator<ChatSurface, string>(10_000);
  let newSessionRequestCount = 0;
  const selectionGenerations = new Map<ChatSurface, number>();

  function beginSelectionGeneration(webview: ChatSurface): number {
    const generation = (selectionGenerations.get(webview) || 0) + 1;
    selectionGenerations.set(webview, generation);
    return generation;
  }

  function isCurrentSelectionGeneration(webview: ChatSurface, generation: number): boolean {
    return selectionGenerations.get(webview) === generation;
  }

  async function newSession(webview: ChatSurface, repositoryPath?: string, model?: string): Promise<Record<string, unknown> | undefined> {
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
      opts.repositoryPathForSession(newId);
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
    webview: ChatSurface,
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

  async function selectSession(webview: ChatSurface, sessionId: string, restoredFromDom = false): Promise<Record<string, unknown> | undefined> {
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
        : `Could not open session ${sessionId}: ${describeError(err)}`.slice(0, 600);
      // Now, because restoring the session before can take a while.
      void host().ui.error(text);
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
        shown: true,
      });
      return;
    }
  }

  /** Point a second surface at a session another surface already fetched, without re-hitting the server. */
  function adoptSessionMessage(
    target: ChatSurface,
    source: ChatSurface,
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

  async function exportSession(_webview: ChatSurface, sessionId: string): Promise<void> {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const res = await opts.nodeFetch(`${base}/api/sessions/export/${sessionId}`, { headers: opts.requestHeaders() });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (!res.ok) throw new Error(`Could not export the session: HTTP ${res.status}`);
    const data = await res.json() as Record<string, unknown>;
    const content = JSON.stringify(data, null, 2);
    const title = String(data.title || "session").replace(/[^a-zA-Z0-9_-]/g, "_").substring(0, 40);
    const filePath = await host().ui.saveFile({
      defaultPath: `tars-session-${title}.json`,
      filters: { "JSON": ["json"] },
    });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (filePath) {
      await host().files.write(filePath, Buffer.from(content, "utf-8"));
      host().ui.info(`Session exported to ${filePath}`);
    }
  }

  async function fetchSessionDebugLogs(webview: ChatSurface, sessionId: string, tailLines?: number): Promise<void> {
    if (!sessionId) {
      host().ui.warn("No session id selected to fetch logs for");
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
        host().ui.warn(`Failed to fetch logs: HTTP ${res.status} ${body.slice(0, 200)}`);
        return;
      }
      const payload = await res.json() as { ok?: boolean; session_id?: string; session_title?: string; log_path?: string; lines?: string[] };
      if (scope !== backendScopeId(opts.serverUrl())) return;
      const header = `# Session logs for ${sessionId}\n\nTitle: ${payload.session_title || ""}\nLog path: ${payload.log_path || ""}\n\n`;
      const content = header + (Array.isArray(payload.lines) ? payload.lines.join("\n") : String(payload.lines || ""));
      await host().files.showUntitled(content, "markdown");
    } catch (err) {
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.tarsDiagLine(`fetchSessionDebugLogs failed: ${String(err)}`);
      host().ui.warn(`Could not fetch logs: ${describeError(err)}`);
    }
  }

  async function importSession(webview: ChatSurface): Promise<void> {
    const filePath = await host().ui.selectFile({
      filters: { "JSON": ["json"] },
      openLabel: "Import Session",
    });
    if (!filePath) {
      return;
    }
    let data: unknown;
    try {
      data = JSON.parse(await fs.promises.readFile(filePath, "utf-8"));
    } catch (error) {
      throw new Error(`Could not read ${filePath}: ${describeError(error)}`);
    }
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const res = await opts.nodeFetch(`${base}/api/sessions/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...opts.requestHeaders(webview) },
      body: JSON.stringify(data),
    });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    opts.updateCookie(res, webview);
    if (!res.ok) throw new Error(`Could not import the session: HTTP ${res.status} ${(await res.text()).slice(0, 200)}`);
    const result = await res.json() as { session_id?: string };
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (result.session_id) {
      opts.setSurfaceSession(webview, result.session_id);
      opts.surfaceState(webview).lastConfirmedSessionId = result.session_id;
    }
    await opts.initPanel(webview);
    host().ui.info("Session imported");
  }

  async function deleteSession(webview: ChatSurface, sessionId: string): Promise<void> {
    opts.stopWatchStream(webview);
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    try {
      const response = await opts.nodeFetch(`${base}/api/sessions/${sessionId}`, {
        method: "DELETE",
        headers: opts.requestHeaders(webview),
      });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      if (!response.ok) throw new Error(`Could not delete the session: HTTP ${response.status}`);
    } catch (error) {
      // The session is still there, so its page follows it again.
      void opts.initPanel(webview, true);
      throw error;
    }
    opts.clearDeletedSessionState([sessionId]);
    opts.broadcastToWebviews({ type: "sessionDeleted", backendScope: scope, sessionId });
    await opts.initPanel(webview);
  }

  async function requestRenameSession(webview: ChatSurface, sessionId: string, currentTitle?: string): Promise<void> {
    const scope = backendScopeId(opts.serverUrl());
    const trimmedSessionId = (sessionId || "").trim();
    if (!trimmedSessionId) {
      host().ui.warn("Select a session before renaming.");
      return;
    }

    const nextTitle = await host().ui.input({
      title: "Rename session",
      prompt: "Enter a new title for this session",
      value: (currentTitle || "Untitled").trim() || "Untitled",
      validateInput: (value) => {
        if (!value.trim()) {
          return "Session title cannot be empty.";
        }
        return undefined;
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

  async function renameSession(webview: ChatSurface, sessionId: string, title: string): Promise<void> {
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
      host().ui.warn(`Failed to rename session: HTTP ${res.status} ${errBody.slice(0, 160)}`);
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
