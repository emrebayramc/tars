import * as vscode from "vscode";

import type { SessionStatePayload, SessionSummary } from "./sessionMessages";
import type { SurfaceState } from "./watchState";
import { RETAIN_HIDDEN_CHAT_CONTEXT } from "./webviewLifecyclePolicy";
import { executorPanelOpenOptions, shouldRequestPanelInputFocus } from "./executorPanelOptions";
import { backendModeForUrl } from "./backendConfig";
import { backendScopeId } from "./backendSessionScope";

export interface OpenTarsPanelOptions {
  pinnedSessionId?: string;
  /** Hydrate this new pinned surface before delivering live executor events. */
  initializePinnedSession?: boolean;
  /** When true, create the panel without activating its editor tab. */
  preserveFocus?: boolean;
}

interface PanelControllerOptions {
  extensionUri: vscode.Uri;
  getDashboardWebview: () => vscode.Webview | undefined;
  getChatPanel: () => vscode.WebviewPanel | undefined;
  setChatPanel: (panel: vscode.WebviewPanel | undefined) => void;
  editorChatPanels: Set<vscode.WebviewPanel>;
  surfaceStates: Map<vscode.Webview, SurfaceState>;
  surfaceState: (webview: vscode.Webview) => SurfaceState;
  disposeSurface: (webview: vscode.Webview) => void;
  setSurfaceSession: (webview: vscode.Webview, sessionId: string) => void;
  setWatchResumeCursor: (webview: vscode.Webview, snapshot?: SessionStatePayload["live_stream"] | null) => void;
  requestHeaders: (webview?: vscode.Webview) => Record<string, string>;
  nodeFetch: typeof globalThis.fetch;
  serverUrl: () => string;
  tarsDiagLine: (message: string) => void;
  initPanel: (webview: vscode.Webview, background?: boolean) => Promise<void>;
  handleWebviewMessage: (webview: vscode.Webview, msg: unknown) => Promise<void>;
  stopWatchStream: (webview?: vscode.Webview) => void;
  clearQueuedChatForBackend: (webview: vscode.Webview) => void;
  getLastKnownSessions: () => SessionSummary[];
  selectSession: (webview: vscode.Webview, sessionId: string) => Promise<Record<string, unknown> | undefined>;
  buildHtml: (webview: vscode.Webview, surface: "chat" | "dashboard") => string;
}

export interface PanelController {
  syncChatPanel: (source: vscode.Webview) => Promise<void>;
  syncDashboardSessionFromChatWebview: (sourceWebview: vscode.Webview, sessionId?: string) => Promise<void>;
  openTarsPanel: (opts?: OpenTarsPanelOptions) => Promise<void>;
  ensureExecutorPanelForSession: (sessionId: string) => Promise<{ webview: vscode.Webview; newlyCreated: boolean } | undefined>;
  findPanelForSession: (sessionId: string) => vscode.Webview | undefined;
  revealPanelForSession: (sessionId: string) => vscode.Webview | undefined;
}

export function panelTitleForSession(sessionId: string, sessionTitle?: string): string {
  const trimmedTitle = (sessionTitle || "").trim();
  if (trimmedTitle) {
    return `TARS · ${trimmedTitle}`;
  }
  const trimmed = (sessionId || "").trim();
  if (!trimmed) return "TARS Chat";
  const shortId = trimmed.length > 8 ? trimmed.slice(0, 8) : trimmed;
  return `TARS · ${shortId}`;
}

export function updatePanelTitleForSession(
  editorChatPanels: Set<vscode.WebviewPanel>,
  panelOrWebview: vscode.WebviewPanel | vscode.Webview | undefined,
  sessionId: string,
  sessionTitle?: string,
): void {
  if (!panelOrWebview) return;
  const panel = "webview" in panelOrWebview
    ? panelOrWebview
    : [...editorChatPanels].find(candidate => candidate.webview === panelOrWebview);
  if (!panel) return;
  const next = panelTitleForSession(sessionId, sessionTitle);
  if (panel.title !== next) panel.title = next;
}

export function createPanelController(opts: PanelControllerOptions): PanelController {
  const sessionTitleForId = (sessionId: string): string | undefined => {
    const trimmedId = (sessionId || "").trim();
    if (!trimmedId) {
      return undefined;
    }
    const found = opts.getLastKnownSessions().find((session) => session.id === trimmedId);
    const trimmedTitle = (found?.title || "").trim();
    return trimmedTitle || undefined;
  };

  async function syncChatPanel(source: vscode.Webview) {
    for (const panel of opts.editorChatPanels) {
      const targetWebview = panel.webview;
      if (targetWebview === source) {
        continue;
      }

      try {
        const nextSessionId = (opts.surfaceState(targetWebview).currentSessionId || "").trim();

        if (!nextSessionId) {
          await opts.initPanel(targetWebview, true);
          continue;
        }

        const loaded = await opts.selectSession(targetWebview, nextSessionId);
        if (loaded) {
          targetWebview.postMessage(loaded);
        }
      } catch (err) {
        opts.tarsDiagLine(`syncChatPanel failed for a target webview: ${String(err)}`);
      }
    }
  }


  async function syncDashboardSessionFromChatWebview(
    sourceWebview: vscode.Webview,
    sessionId?: string,
  ): Promise<void> {
    const dashboardWebview = opts.getDashboardWebview();
    if (!dashboardWebview || dashboardWebview === sourceWebview) {
      return;
    }
    const nextSessionId = (sessionId || opts.surfaceState(sourceWebview).currentSessionId || "").trim();
    if (!nextSessionId) {
      return;
    }
    const dashboardState = opts.surfaceState(dashboardWebview);
    if (dashboardState.currentSessionId === nextSessionId &&
        dashboardState.lastConfirmedSessionId === nextSessionId) {
      return;
    }
    const loaded = await opts.selectSession(dashboardWebview, nextSessionId);
    if (loaded) {
      dashboardWebview.postMessage(loaded);
    }
  }

  async function openTarsPanel(openOpts: OpenTarsPanelOptions = {}): Promise<void> {
    const initialTitle = openOpts.pinnedSessionId
      ? panelTitleForSession(openOpts.pinnedSessionId, sessionTitleForId(openOpts.pinnedSessionId))
      : "TARS Chat";
    const panel = vscode.window.createWebviewPanel(
      "tars.chatEditor",
      initialTitle,
      {
        viewColumn: vscode.ViewColumn.Active,
        preserveFocus: openOpts.preserveFocus === true,
      },
      {
        enableScripts: true,
        retainContextWhenHidden: RETAIN_HIDDEN_CHAT_CONTEXT,
        localResourceRoots: [vscode.Uri.joinPath(opts.extensionUri, "media")],
      },
    );
    opts.setChatPanel(panel);
    opts.editorChatPanels.add(panel);
    panel.webview.html = opts.buildHtml(panel.webview, "chat");
    const panelWebview = panel.webview;
    panelWebview.onDidReceiveMessage((msg) => {
      void opts.handleWebviewMessage(panelWebview, msg);
    });
    panel.onDidChangeViewState((evt) => {
      if (!evt.webviewPanel.active) {
        return;
      }
      opts.setChatPanel(evt.webviewPanel);
      const activeSessionId = (opts.surfaceState(panelWebview).currentSessionId || "").trim();
      if (activeSessionId) {
        void syncDashboardSessionFromChatWebview(panelWebview, activeSessionId).catch(err => {
          opts.tarsDiagLine(`tab activation session sync failed: ${String(err)}`);
        });
      }
    });
    panel.onDidDispose(() => {
      opts.clearQueuedChatForBackend(panelWebview);
      opts.stopWatchStream(panelWebview);
      opts.disposeSurface(panelWebview);
      opts.editorChatPanels.delete(panel);
      if (opts.getChatPanel() === panel) {
        let replacement: vscode.WebviewPanel | undefined;
        for (const existingPanel of opts.editorChatPanels) {
          replacement = existingPanel;
        }
        opts.setChatPanel(replacement);
      }
      if (!opts.getDashboardWebview() && opts.editorChatPanels.size === 0) {
        opts.stopWatchStream();
      }
    });
    if (openOpts.pinnedSessionId) {
      opts.setSurfaceSession(panel.webview, openOpts.pinnedSessionId);
      opts.surfaceState(panel.webview).lastKnownHistoryLength = 0;
      opts.setWatchResumeCursor(panel.webview, null);
      // Pinned panels skip initPanel, but must accept their scoped session messages.
      const base = opts.serverUrl();
      panel.webview.postMessage({
        type: "backendContext",
        backendEnvironment: backendModeForUrl(base),
        backendScope: backendScopeId(base),
      });
      if (openOpts.initializePinnedSession) {
        const loaded = await opts.selectSession(panel.webview, openOpts.pinnedSessionId);
        if (loaded) {
          panel.webview.postMessage(loaded);
        }
      } else {
        void (async () => {
          try {
            const res = await opts.nodeFetch(`${opts.serverUrl()}/api/health`, {
              signal: AbortSignal.timeout(8000),
              headers: opts.requestHeaders(panel.webview),
            });
            if (res.ok) {
              panel.webview.postMessage({ type: "backendStatus", online: true });
            }
          } catch (err) {
            opts.tarsDiagLine(`pinned-panel health probe failed: ${String(err)}`);
          }
        })();
      }
    } else {
      await opts.initPanel(panel.webview);
    }
    void syncDashboardSessionFromChatWebview(panel.webview).catch(err => {
      opts.tarsDiagLine(`panel session sync failed: ${String(err)}`);
    });
    if (shouldRequestPanelInputFocus(openOpts)) {
      panel.webview.postMessage({ type: "focusInput" });
    }
  }

  async function ensureExecutorPanelForSession(
    sessionId: string,
  ): Promise<{ webview: vscode.Webview; newlyCreated: boolean } | undefined> {
    const existing = findPanelForSession(sessionId);
    if (existing) {
      return { webview: existing, newlyCreated: false };
    }
    await openTarsPanel(executorPanelOpenOptions(sessionId));
    const webview = opts.getChatPanel()?.webview;
    return webview ? { webview, newlyCreated: true } : undefined;
  }

  function findPanelForSession(sessionId: string): vscode.Webview | undefined {
    const wanted = (sessionId || "").trim();
    if (!wanted) {
      return undefined;
    }
    for (const panel of opts.editorChatPanels) {
      if ((opts.surfaceState(panel.webview).currentSessionId || "").trim() === wanted) {
        return panel.webview;
      }
    }
    return undefined;
  }

  /** Bring the editor tab already showing this session to the front, if one is open. */
  function revealPanelForSession(sessionId: string): vscode.Webview | undefined {
    const panelWebview = findPanelForSession(sessionId);
    if (!panelWebview) {
      return undefined;
    }
    const panel = [...opts.editorChatPanels].find(candidate => candidate.webview === panelWebview);
    if (!panel) {
      return undefined;
    }
    opts.setChatPanel(panel);
    panel.reveal(panel.viewColumn, false);
    return panelWebview;
  }

  return {
    syncChatPanel,
    syncDashboardSessionFromChatWebview,
    openTarsPanel,
    ensureExecutorPanelForSession,
    findPanelForSession,
    revealPanelForSession,
  };
}
