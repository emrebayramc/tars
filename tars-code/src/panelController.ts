import { describeError } from "./backendConfig";
import { host, type ChatPanel, type ChatSurface, type PageResources } from "./host";

import type { SessionStatePayload, SessionSummary } from "./sessionMessages";
import type { SurfaceState } from "./watchState";
import { RETAIN_HIDDEN_CHAT_CONTEXT } from "./webviewLifecyclePolicy";
import { executorPanelOpenOptions, shouldRequestPanelInputFocus } from "./executorPanelOptions";
import { backendContextMessage } from "./backendSessionScope";

export interface OpenTarsPanelOptions {
  pinnedSessionId?: string;
  /** Hydrate this new pinned surface before delivering live executor events. */
  initializePinnedSession?: boolean;
  /** When true, create the panel without activating its editor tab. */
  preserveFocus?: boolean;
}

interface PanelControllerOptions {
  getDashboardWebview: () => ChatSurface | undefined;
  getChatPanel: () => ChatPanel | undefined;
  setChatPanel: (panel: ChatPanel | undefined) => void;
  editorChatPanels: Set<ChatPanel>;
  surfaceStates: Map<ChatSurface, SurfaceState>;
  surfaceState: (webview: ChatSurface) => SurfaceState;
  disposeSurface: (webview: ChatSurface) => void;
  setSurfaceSession: (webview: ChatSurface, sessionId: string) => void;
  setWatchResumeCursor: (webview: ChatSurface, snapshot?: SessionStatePayload["live_stream"] | null) => void;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  nodeFetch: typeof globalThis.fetch;
  serverUrl: () => string;
  tarsDiagLine: (message: string) => void;
  initPanel: (webview: ChatSurface, background?: boolean) => Promise<void>;
  handleWebviewMessage: (webview: ChatSurface, msg: unknown) => Promise<void>;
  stopWatchStream: (webview?: ChatSurface) => void;
  clearQueuedChatForBackend: (webview: ChatSurface) => void;
  getLastKnownSessions: () => SessionSummary[];
  selectSession: (webview: ChatSurface, sessionId: string) => Promise<Record<string, unknown> | undefined>;
  buildHtml: (page: PageResources, surface: "chat") => string;
}

export interface PanelController {
  syncChatPanel: (source: ChatSurface) => Promise<void>;
  syncDashboardSessionFromChatWebview: (sourceWebview: ChatSurface, sessionId?: string) => Promise<void>;
  openTarsPanel: (opts?: OpenTarsPanelOptions) => Promise<void>;
  ensureExecutorPanelForSession: (sessionId: string) => Promise<{ webview: ChatSurface; newlyCreated: boolean } | undefined>;
  findPanelForSession: (sessionId: string) => ChatSurface | undefined;
  revealPanelForSession: (sessionId: string) => ChatSurface | undefined;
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
  editorChatPanels: Set<ChatPanel>,
  panelOrWebview: ChatPanel | ChatSurface | undefined,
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

  async function syncChatPanel(source: ChatSurface) {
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
    sourceWebview: ChatSurface,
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
    const panel = host().ui.createPanel({
      viewType: "tars.chatEditor",
      title: initialTitle,
      preserveFocus: openOpts.preserveFocus === true,
      retainWhenHidden: RETAIN_HIDDEN_CHAT_CONTEXT,
      loadsMedia: true,
    });
    opts.setChatPanel(panel);
    opts.editorChatPanels.add(panel);
    panel.setHtml(page => opts.buildHtml(page, "chat"));
    const panelWebview = panel.webview;
    panel.onDidReceiveMessage((msg) => {
      opts.handleWebviewMessage(panelWebview, msg).catch(error => { void host().ui.error(describeError(error)); });
    });
    panel.onDidActivate(() => {
      opts.setChatPanel(panel);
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
        let replacement: ChatPanel | undefined;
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
      panel.webview.postMessage(backendContextMessage(base));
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
  ): Promise<{ webview: ChatSurface; newlyCreated: boolean } | undefined> {
    const existing = findPanelForSession(sessionId);
    if (existing) {
      return { webview: existing, newlyCreated: false };
    }
    await openTarsPanel(executorPanelOpenOptions(sessionId));
    const webview = opts.getChatPanel()?.webview;
    return webview ? { webview, newlyCreated: true } : undefined;
  }

  function findPanelForSession(sessionId: string): ChatSurface | undefined {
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
  function revealPanelForSession(sessionId: string): ChatSurface | undefined {
    const panelWebview = findPanelForSession(sessionId);
    if (!panelWebview) {
      return undefined;
    }
    const panel = [...opts.editorChatPanels].find(candidate => candidate.webview === panelWebview);
    if (!panel) {
      return undefined;
    }
    opts.setChatPanel(panel);
    panel.reveal();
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
