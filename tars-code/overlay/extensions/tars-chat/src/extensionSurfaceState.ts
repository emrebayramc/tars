import * as vscode from "vscode";

import { emptyWatchCursor, type SurfaceState } from "./watchState";
import { closeExtensionBrowserSessions } from "./browserSession";
import type { SessionSummary } from "./sessionMessages";
import { updatePanelTitleForSession } from "./panelController";
import { refreshEditorChatPanelTitles, resolveSessionTitle } from "./sessionTitleController";

export interface SurfaceStateController {
  surfaceStates: Map<vscode.Webview, SurfaceState>;
  surfaceState(webview: vscode.Webview): SurfaceState;
  disposeSurface(webview: vscode.Webview): void;
  isSurfaceDisposed(webview: vscode.Webview): boolean;
  setLastKnownSessions(sessions: SessionSummary[]): void;
  getLastKnownSessions(): SessionSummary[];
  setSurfaceSession(webview: vscode.Webview, sessionId: string): void;
}

interface SurfaceStateControllerOptions {
  getSessionCookie(): string | undefined;
  getCurrentSessionId(): string | undefined;
  setGlobalSession(sessionCookie: string, sessionId: string): void;
  persistLastSessionId(sessionId: string): void;
  hydrateSessionRepository(sessionId: string, repositoryPath: string | undefined): void;
  registerBackendRepository(backendRepositoryId: string | undefined, repositoryPath: string | undefined): void;
  editorChatPanels: Set<vscode.WebviewPanel>;
}

/** Owns webview-local session state while keeping dashboard compatibility state in the extension host. */
export function createSurfaceStateController(options: SurfaceStateControllerOptions): SurfaceStateController {
  const surfaceStates = new Map<vscode.Webview, SurfaceState>();
  const disposedSurfaces = new WeakSet<vscode.Webview>();
  let lastKnownSessions: SessionSummary[] = [];

  function newSurfaceState(): SurfaceState {
    return {
      sessionCookie: options.getSessionCookie(),
      currentSessionId: options.getCurrentSessionId(),
      lastConfirmedSessionId: options.getCurrentSessionId(),
      lastKnownHistoryLength: 0,
      watchResumeCursor: emptyWatchCursor(),
      chatStreamOwnsLiveEvents: false,
      watchDeliveredTerminalKeys: [],
    };
  }

  function surfaceState(webview: vscode.Webview): SurfaceState {
    // Late stream callbacks still reach a closed surface. Handing them a
    // detached state keeps the map from resurrecting an entry that nothing can
    // ever clean up again, which previously leaked a reconnect timer per close.
    if (disposedSurfaces.has(webview)) {
      return newSurfaceState();
    }
    let state = surfaceStates.get(webview);
    if (!state) {
      state = newSurfaceState();
      surfaceStates.set(webview, state);
    }
    return state;
  }

  function disposeSurface(webview: vscode.Webview): void {
    disposedSurfaces.add(webview);
    const state = surfaceStates.get(webview);
    if (state?.watchRetryTimer) {
      clearTimeout(state.watchRetryTimer);
      state.watchRetryTimer = undefined;
    }
    if (state?.watchAbort) {
      state.watchAbort.abort();
      state.watchAbort = undefined;
    }
    surfaceStates.delete(webview);
    releaseUnseenSession(state?.currentSessionId);
  }

  function releaseUnseenSession(sessionId: string | undefined): void {
    if (sessionId && ![...surfaceStates.values()].some(state => state.currentSessionId === sessionId)) {
      closeExtensionBrowserSessions(sessionId);
    }
  }

  function isSurfaceDisposed(webview: vscode.Webview): boolean {
    return disposedSurfaces.has(webview);
  }

  function setLastKnownSessions(sessions: SessionSummary[]): void {
    const previousById = new Map(lastKnownSessions.map(session => [session.id, session]));
    const mergedSessions = sessions.map(session => {
      const previous = previousById.get(session.id);
      return {
        ...previous,
        ...session,
        working_dir: session.working_dir || previous?.working_dir,
        repository_id: session.repository_id || previous?.repository_id,
        title: session.title || previous?.title || "",
      };
    });
    for (const session of mergedSessions) {
      options.hydrateSessionRepository(session.id, session.working_dir);
      options.registerBackendRepository(session.repository_id, session.working_dir);
    }
    lastKnownSessions = mergedSessions;
    refreshEditorChatPanelTitles({
      editorChatPanels: options.editorChatPanels,
      surfaceState,
      sessionTitleForId: sessionId => resolveSessionTitle(lastKnownSessions, sessionId),
    });
  }

  function getLastKnownSessions(): SessionSummary[] {
    return lastKnownSessions;
  }

  function setSurfaceSession(webview: vscode.Webview, sessionId: string): void {
    const state = surfaceState(webview);
    const previousSessionId = state.currentSessionId;
    if (previousSessionId !== sessionId) {
      state.watchResumeCursor = emptyWatchCursor();
    }
    state.currentSessionId = sessionId;
    if (previousSessionId !== sessionId) releaseUnseenSession(previousSessionId);
    state.sessionCookie = `tars_session=${sessionId}`;
    options.setGlobalSession(state.sessionCookie, sessionId);
    options.persistLastSessionId(sessionId);
    const title = resolveSessionTitle(lastKnownSessions, sessionId);
    if (title || previousSessionId !== sessionId) {
      updatePanelTitleForSession(options.editorChatPanels, webview, sessionId, title);
    }
  }

  return {
    surfaceStates,
    surfaceState,
    disposeSurface,
    isSurfaceDisposed,
    setLastKnownSessions,
    getLastKnownSessions,
    setSurfaceSession,
  };
}
