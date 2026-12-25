import { startupExecutionPolicy } from "./executionPolicy";
import { host, type ChatPanel, type ChatSurface, type HostContext, type HostLog, type KeyValueStore, type SecretStore } from "./host";
import * as path from "path";
import type { ChildProcess } from "child_process";

import { ExecutorContextRegistry } from './executorContext';
import { createHandleRemoteToolExecute, formatError } from "./remoteToolExecutionController";
import { createCompletedRemoteToolResultStore } from "./extensionRemoteToolResults";
import { FileRemoteToolResultStore } from "./remoteToolResultStore";
import { createWatchStreamController } from "./watchStreamController";
import { createChatStreamController } from "./chatStreamController";
import { backendLastSessionId, backendScopedEmptyLoadSessionMessage, backendScopedLoadSessionMessage, createBackendScopeLifecycle, persistBackendLastSessionId, resetBackendSessionScope } from "./backendSessionScope";
import { createExecutionSessionStarter } from "./executionSessionStartup";
import { createClientQwenCredentials } from "./clientQwenCredentials";
import { disposeCodebaseIndex, setCodebaseIndexProgressSink, startCodebaseIndexForWorkspace } from "./codebaseIndex";
import { closeAllBrowserSessions } from "./browserSession";
import { executeToolBatchLocally, killAllActiveProcessGroups, killActiveProcessGroupsForSession, setCodebaseIndexConnection } from "./toolExecutor";
import { initializeApiKey, isLocalUrl, resolveApiKey, serverUrl } from "./backendConfig";
import { promptForConnectionSetup } from "./setup";
import { buildChatSurfaceHtmlForWebview } from "./chatSurfaceBody";
import { gatherLocalProjectSkills, gatherWorkspaceContext, collectIdeContext, trackRecentlyViewed } from "./workspaceContext";
import {
  createRepositoryContextRegistry,
  defaultRepositoryPath,
  ensureSessionRepository,
  hydrateSessionRepository,
  knownRepositoryRemotes,
  registerBackendRepository,
  repositoryIdentityForSession,
  repositoryPathForId,
  repositoryPathForSession,
  repositoryRemote,
  setRepositoryContextRegistry,
  selectedExecutionRootForSession,
} from "./repositoryContext";
import { createRepositoryDirectoryController } from "./repositoryDirectoryController"; import { clearDeletedSessionState } from "./repositoryDeletionState";
import { createSettingsController } from "./settingsController";
import { createSessionController } from "./sessionController";
import { createWebviewMessageController } from "./webviewMessageController";
import { createTurnInjectionController } from "./turnInjectionController";
import { createPanelController, type PanelController } from "./panelController";
import { createRuntimeController, type RuntimeController } from "./runtimeController";
import { registerExtensionDiagnostics } from "./extensionDiagnosticsSetup";
import type { CopyContext } from "./webviewMessageTypes";
import { checkTarsBuildVersion, checkTarsReleaseManifest, installAvailableTarsUpdate, startTarsUpdateChecks } from "./updateIndicator";
import { logConnectionConfig as logResolvedConnectionConfig } from "./webviewSurfaceHelpers";
import { createExtensionConnection } from "./extensionConnection";
import { createExtensionWebviewSurfaces } from "./extensionWebviewSurfaces";
import { createRunManualUpdateCheck } from "./updateCheckController";
import { createRuntimeLogController, type RuntimeLogController } from "./runtimeLogController";
import { createSurfaceStateController } from "./extensionSurfaceState";
import { startSessionActivityPolling } from "./sessionActivityPoller";
import { startSessionListStream } from "./sessionListStream";
import { configureSessionHistoryCache } from "./sessionHistoryCache";
import { clearQueuedChatForBackend } from "./chatRetryQueue";
import { initializeWebSearchStartup } from "./webSearchStartup";
import { pickSessionModel } from "./sessionModelSelection";

// VS Code patches globalThis.fetch with @vscode/proxy-agent, which wraps it in
// proxy resolution and sometimes electron.net.fetch.  This breaks cloud backend
// connections (TypeError: fetch failed) when the proxy layer misbehaves.
// Use the original Node.js fetch directly to avoid this.
const nodeFetch: typeof globalThis.fetch =
  (globalThis as any).__vscodeOriginalFetch ?? globalThis.fetch;

let dashboardWebview: ChatSurface | undefined;
let chatPanel: ChatPanel | undefined;
let sessionCookie: string | undefined;
let currentSessionId: string | undefined;
const activeAborts = new Map<string, AbortController>();
let watchAbort: AbortController | undefined;
let watchRetryTimer: ReturnType<typeof setTimeout> | undefined;
let wsState: KeyValueStore | undefined;
let secretStorage: SecretStore | undefined;
const qwenCredentials = createClientQwenCredentials(() => secretStorage, serverUrl);
let remoteToolResultStore: FileRemoteToolResultStore | undefined;
const persistLastSessionId = (id: string) => persistBackendLastSessionId(wsState, serverUrl(), id);
const getLastSessionId = (): string | undefined => backendLastSessionId(wsState, serverUrl());
const buildLoadSessionMessage = (id: string, payload: import("./sessionMessages").SessionStatePayload, background?: boolean) =>
  backendScopedLoadSessionMessage(serverUrl(), id, payload, background);
const emptyLoadSessionMessage = (id: string, sessions: import("./sessionMessages").SessionSummary[], loading?: boolean) =>
  backendScopedEmptyLoadSessionMessage(serverUrl(), id, sessions, loading);

const completedRemoteToolResultStore = createCompletedRemoteToolResultStore(
  () => remoteToolResultStore,
);
let backendProcess: ChildProcess | undefined;
let lastCopyContext: CopyContext | undefined;
let tarsDiag: HostLog | undefined;
let runtimeLogController: RuntimeLogController | undefined;

const editorChatPanels = new Set<ChatPanel>();
const surfaceStateController = createSurfaceStateController({
  getSessionCookie: () => sessionCookie,
  getCurrentSessionId: () => currentSessionId,
  setGlobalSession: (nextCookie, nextSessionId) => {
    sessionCookie = nextCookie;
    currentSessionId = nextSessionId;
  },
  persistLastSessionId,
  hydrateSessionRepository,
  registerBackendRepository,
  editorChatPanels,
});
const {
  surfaceStates,
  surfaceState,
  disposeSurface,
  isSurfaceDisposed,
  setLastKnownSessions,
  getLastKnownSessions,
  setSurfaceSession,
} = surfaceStateController;

const { allOpenWebviews, activeChatWebview, broadcastToWebviews } = createExtensionWebviewSurfaces({
  getDashboardWebview: () => dashboardWebview,
  editorChatPanels,
  getChatPanelWebview: () => chatPanel?.webview,
});

const openRuntimeLog = async (): Promise<void> => {
  if (!runtimeLogController) {
    void host().ui.warn("TARS runtime log is not initialized yet.");
    return;
  }
  await runtimeLogController.openRuntimeLog();
};

const tarsDiagLine = (message: string): void => runtimeLogController?.log(message);

/** Logs effective URLs and folders so two windows can be compared from Output → TARS Chat. */
const logConnectionConfig = (): void => {
  if (tarsDiag) logResolvedConnectionConfig(tarsDiagLine, serverUrl);
};

const { currentToolExecutionSessionId, requestHeaders, updateCookie } = createExtensionConnection({
  getSessionCookie: () => sessionCookie,
  getCurrentSessionId: () => currentSessionId,
  surfaceState,
  setGlobalSession: (cookie, sessionId) => {
    sessionCookie = cookie;
    currentSessionId = sessionId;
  },
  persistLastSessionId,
  resolveApiKey,
});
const providerHeaders = async (webview: ChatSurface) =>
  ({ ...requestHeaders(webview), "X-TARS-Client-Model-Resume": "1", ...await qwenCredentials.headers(serverUrl()) });

const remoteToolExecutorId = crypto.randomUUID();
const executorContexts = new ExecutorContextRegistry({ fetch: nodeFetch, headers: requestHeaders,
  updateCookie, currentOrigin: serverUrl, selectedLocalRoot: selectedExecutionRootForSession, executorId: remoteToolExecutorId });
async function prepareExecutionContext(_webview: ChatSurface, sessionId: string): Promise<void> {
  await executorContexts.prepare(serverUrl(), sessionId);
}

const handleRemoteToolExecute = createHandleRemoteToolExecute({
  currentToolExecutionSessionId,
  repositoryPathForSession,
  executeToolBatchLocally,
  requestHeaders,
  updateCookie,
  nodeFetch,
  serverUrl,
  tarsDiagLine,
  executorId: remoteToolExecutorId,
  executorContexts,
  completedResultStore: completedRemoteToolResultStore,
});

const watchStreamController = createWatchStreamController({
  surfaceState,
  isSurfaceDisposed,
  allOpenWebviews,
  activeChatWebview,
  getCurrentSessionId: () => currentSessionId,
  getGlobalWatchRetryTimer: () => watchRetryTimer,
  setGlobalWatchRetryTimer: (timer) => { watchRetryTimer = timer; },
  getGlobalWatchAbort: () => watchAbort,
  setGlobalWatchAbort: (abort) => { watchAbort = abort; },
  requestHeaders, modelHeaders: (origin, scope) => qwenCredentials.headers(origin, scope),
  nodeFetch,
  serverUrl,
  initPanel: (webview, background) => getRuntimeController().initPanel(webview, background),
  formatError,
  tarsDiagLine,
  handleRemoteToolExecute,
  broadcastToWebviews,
  getSidebarWebview: () => dashboardWebview,
  getChatPanelWebview: () => chatPanel?.webview,
  getActiveAbort: (sid: string) => activeAborts.get(sid),
});

const {
  stopWatchStream,
  reconnectAfterChatStreamDrop,
  setWatchResumeCursor,
  advanceWatchResumeCursor,
  startWatchStream,
} = watchStreamController;

const chatStreamController = createChatStreamController({
  prepareExecutionContext,
  createExecutionSession: startupExecutionPolicy.configured ? createExecutionSessionStarter({
    defaultRepositoryPath, serverUrl, requestHeaders, nodeFetch, updateCookie, hydrateSessionRepository,
  }) : undefined,
  surfaceState,
  setSurfaceSession,
  activeAborts,
  stopWatchStream,
  setWatchResumeCursor,
  advanceWatchResumeCursor,
  reconnectAfterChatStreamDrop,
  startWatchStream,
  requestHeaders: (webview) => requestHeaders(webview),
  providerHeaders,
  nodeFetch,
  serverUrl,
  updateCookie,
  initPanel: (webview, background) => getRuntimeController().initPanel(webview, background),
  formatError,
  tarsDiagLine,
  handleRemoteToolExecute,
  broadcastToWebviews,
  gatherWorkspaceContext,
  gatherLocalProjectSkills,
  collectIdeContext,
  ensureSessionRepository,
});

const backendScopeLifecycle = createBackendScopeLifecycle({
  serverUrl, webviews: allOpenWebviews, log: tarsDiagLine, initPanel: webview => getRuntimeController().initPanel(webview),
  reset: () => resetBackendSessionScope({
    url: serverUrl(), activeAborts, surfaceStates, editorChatPanels, stopWatchStream,
    setLastKnownSessions, clearGlobal: () => { sessionCookie = undefined; currentSessionId = undefined; },
  }),
});
const settingsController = createSettingsController({
  serverUrl,
  nodeFetch,
  requestHeaders,
  updateCookie,
  formatError,
  tarsDiagLine,
  initPanel: (webview, background) => getRuntimeController().initPanel(webview, background),
  resetSessionState: backendScopeLifecycle.synchronize,
  canSwitchBackend: () => activeAborts.size === 0,
  qwenCredentials,
});

const {
  loadSettings,
  saveSettings,
  loadUserRules,
  saveUserRules,
} = settingsController;

const sessionController = createSessionController({
  stopWatchStream,
  setSurfaceSession,
  surfaceState,
  setWatchResumeCursor,
  startWatchStream,
  getLastKnownSessions,
  setLastKnownSessions: (sessions) => { setLastKnownSessions(sessions); },
  emptyLoadSessionMessage,
  buildLoadSessionMessage,
  serverUrl,
  repositoryPathForSession,
  repositoryIdentityForSession,
  ensureSessionRepository,
  hydrateSessionRepository,
  nodeFetch,
  requestHeaders,
  providerHeaders,
  updateCookie,
  tarsDiagLine,
  initPanel: (webview, background) => getRuntimeController().initPanel(webview, background),
  broadcastToWebviews,
});

const {
  newSession,
  selectSession,
  adoptSessionMessage,
  exportSession,
  fetchSessionDebugLogs,
  importSession,
  deleteSession,
  requestRenameSession,
  renameSession,
} = sessionController;

let panelController: PanelController | undefined;
let runtimeController: RuntimeController | undefined;

function getPanelController(): PanelController {
  if (!panelController) {
    throw new Error("Panel controller is not initialized");
  }
  return panelController;
}

function getRuntimeController(): RuntimeController {
  if (!runtimeController) {
    throw new Error("Runtime controller is not initialized");
  }
  return runtimeController;
}

const repositoryDirectoryController = createRepositoryDirectoryController({
  serverUrl,
  nodeFetch,
  requestHeaders,
  knownRepositoryRemotes,
  repositoryRemote,
  hydrateSessionRepository,
  registerBackendRepository,
  initPanel: async (webview) => {
    await getRuntimeController().initPanel(webview);
  },
  tarsDiagLine,
});

const webviewMessageController = createWebviewMessageController({
  injectIntoTurn: createTurnInjectionController({
    surfaceState,
    serverUrl,
    nodeFetch,
    requestHeaders,
  }),
  handleChat: async (webview, text, files, mode, approval, questionAnswers, queuedMessageId, queueOriginId, selectedNextActionSource) => {
    await chatStreamController.handleChat(
      webview,
      text,
      files,
      mode,
      approval,
      questionAnswers,
      queuedMessageId,
      queueOriginId,
      selectedNextActionSource,
    );
  },
  cancelChat: (webview) => {
    getRuntimeController().cancelChat(webview);
  },
  initPanel: async (webview) => {
    await getRuntimeController().initPanel(webview);
  },
  startBackend: async () => {
    await getRuntimeController().startBackend();
  },
  checkHealth: async (webview) => {
    await getRuntimeController().checkHealth(webview);
  },
  loadSettings,
  saveSettings,
  loadUserRules,
  saveUserRules,
  nodeFetch,
  requestHeaders,
  providerHeaders, configureQwen: qwenCredentials.configure,
  serverUrl,
  getDashboardWebview: () => dashboardWebview,
  getChatPanelWebview: () => chatPanel?.webview, broadcastToWebviews,
  setSurfaceSession,
  surfaceState,
  stopWatchStream,
  setWatchResumeCursor,
  startWatchStream,
  emptyLoadSessionMessage,
  getLastKnownSessions,
  setLastKnownHistoryLength: (webview, value) => {
    surfaceState(webview).lastKnownHistoryLength = value;
  },
  openTarsPanel: async (opts) => {
    await getPanelController().openTarsPanel(opts);
  },
  revealPanelForSession: (sessionId) => getPanelController().revealPanelForSession(sessionId),
  syncChatPanel: async (source) => {
    await getPanelController().syncChatPanel(source);
  },
  syncDashboardSessionFromChatWebview: async (sourceWebview, sessionId) => {
    await getPanelController().syncDashboardSessionFromChatWebview(sourceWebview, sessionId);
  },
  newSession,
  selectSession,
  adoptSessionMessage,
  exportSession,
  fetchSessionDebugLogs,
  importSession,
  deleteSession,
  requestRenameSession,
  renameSession,
  repositoryPathForSession,
  clearDeletedSessionState: ids => clearDeletedSessionState(ids, { currentSessionId: () => currentSessionId, clearGlobal: () => { sessionCookie = undefined; currentSessionId = undefined; }, getLastSessionId, persistLastSessionId, getLastKnownSessions, setLastKnownSessions, allOpenWebviews, surfaceState, stopWatchStream }),
  repositoryPathForId,
  registerBackendRepository,
  addRepository: (webview) => repositoryDirectoryController.addRepository(webview),
  setRepositoryHidden: (webview, repositoryId, hidden) =>
    repositoryDirectoryController.setRepositoryHidden(webview, repositoryId, hidden),
  toggleRepositoryTerminalForSession: (sessionId) => {
    const repository = repositoryIdentityForSession(sessionId);
    if (repository) host().terminals.toggleRepository(repository);
  },
  getLastCopyContext: () => lastCopyContext,
  tarsDiagLine,
});

/** Start TARS once; call `setHost` first. The result is what the app needs to draw TARS UI. */
export async function startTars(
  context: HostContext, tarsBuild: string, buildHtml: typeof buildChatSurfaceHtmlForWebview = buildChatSurfaceHtmlForWebview,
) {
  await initializeApiKey(context);
  context.subscriptions.push(backendScopeLifecycle.listen());
  wsState = context.workspaceState;
  secretStorage = context.secrets;
  remoteToolResultStore = new FileRemoteToolResultStore(path.join(context.storagePath, "remote-tool-results"));
  configureSessionHistoryCache(context.storagePath);
  setRepositoryContextRegistry(createRepositoryContextRegistry(context.globalState, () => host().workspace.activeFolder()));
  context.subscriptions.push(startSessionActivityPolling({
    serverUrl,
    requestHeaders: () => requestHeaders(),
    nodeFetch,
    broadcastToWebviews,
    hasOpenWebviews: () => allOpenWebviews().length > 0,
    tarsDiagLine,
  }));
  context.subscriptions.push(startSessionListStream({
    serverUrl,
    requestHeaders: () => requestHeaders(),
    nodeFetch,
    setLastKnownSessions,
    getLastKnownSessions,
    broadcastToWebviews,
    tarsDiagLine,
  }));
  panelController = createPanelController({
    getDashboardWebview: () => dashboardWebview,
    getChatPanel: () => chatPanel,
    setChatPanel: (panel) => {
      chatPanel = panel;
    },
    editorChatPanels,
    surfaceStates,
    surfaceState,
    disposeSurface,
    setSurfaceSession,
    setWatchResumeCursor,
    requestHeaders,
    nodeFetch,
    serverUrl,
    tarsDiagLine,
    initPanel: async (webview, background) => {
      await getRuntimeController().initPanel(webview, background);
    },
    handleWebviewMessage: async (webview, msg) => {
      await webviewMessageController.handleWebviewMessage(webview, msg);
    },
    stopWatchStream,
    clearQueuedChatForBackend,
    getLastKnownSessions,
    selectSession,
    buildHtml,
  });
  runtimeController = createRuntimeController({
    appPath: () => context.appPath,
    logConnectionConfig,
    surfaceState,
    promptForConnectionSetup,
    getLastSessionId,
    setGlobalSession: (nextCookie, nextSessionId) => {
      sessionCookie = nextCookie;
      currentSessionId = nextSessionId;
    },
    serverUrl,
    repositoryPathForSession,
    defaultRepositoryPath,
    reportRepositoryRemotes: (webview) => repositoryDirectoryController.reportRepositoryRemotes(webview),
    isLocalUrl,
    nodeFetch,
    requestHeaders,
    updateCookie,
    tarsDiagLine,
    checkTarsBuildVersion,
    tarsBuild,
    setSurfaceSession,
    persistLastSessionId,
    setLastKnownSessions: (sessions) => {
      setLastKnownSessions(sessions);
    },
    setWatchResumeCursor,
    buildLoadSessionMessage,
    getDashboardWebview: () => dashboardWebview,
    startWatchStream,
    stopWatchStream,
    killAllActiveProcessGroups,
    killActiveProcessGroupsForSession,
    activeAborts,
    getBackendProcess: () => backendProcess,
    setBackendProcess: (process) => {
      backendProcess = process;
    },
  });
  tarsDiag = host().ui.createLog("TARS Chat");
  context.subscriptions.push(tarsDiag);
  runtimeLogController = createRuntimeLogController(context.storagePath, tarsDiag);
  initializeWebSearchStartup(context, tarsDiagLine);
  registerExtensionDiagnostics(context, {
    getActiveAbortCount: () => activeAborts.size,
    getEditorPanelCount: () => editorChatPanels.size,
    getSurfaceCount: () => surfaceStates.size,
    tarsDiagLine,
  });
  startTarsUpdateChecks(context, tarsBuild, nodeFetch, tarsDiagLine);
  const getApiKey = () => resolveApiKey();
  setCodebaseIndexConnection({ serverUrl: serverUrl(), getApiKey });
  setCodebaseIndexProgressSink((msg) => tarsDiag?.appendLine(msg));
  const bootWorkspace = defaultRepositoryPath();
  startCodebaseIndexForWorkspace(bootWorkspace, serverUrl(), getApiKey);
  context.subscriptions.push(
    host().workspace.onDidChangeFolders(() => {
      disposeCodebaseIndex();
      startCodebaseIndexForWorkspace(defaultRepositoryPath(), serverUrl(), getApiKey);
    }),
  );
  context.subscriptions.push({ dispose: () => disposeCodebaseIndex() });
  const runManualUpdateCheck = createRunManualUpdateCheck({
    activeChatWebview,
    nodeFetch,
    serverUrl,
    requestHeaders,
    updateCookie,
    checkTarsBuildVersion,
    checkTarsReleaseManifest,
    tarsBuild,
    tarsDiagLine,
  });

  return {
    defaultRepositoryPath,
    repositoryPathForSession,
    trackRecentlyViewed,
    getPanelController,
    getRuntimeController,
    activeChatWebview,
    getDashboardWebview: () => dashboardWebview,
    getChatPanelWebview: () => chatPanel?.webview,
    handleChat: (webview: ChatSurface, text: string) => chatStreamController.handleChat(webview, text),
    startSession: webviewMessageController.startSession,
    addRepository: repositoryDirectoryController.addRepository,
    pickModel: (webview: ChatSurface, currentModel?: string) => pickSessionModel("Choose a model", {
      fetch: nodeFetch, serverUrl,
      requestHeaders: () => providerHeaders(webview),
      authHeaders: () => requestHeaders(webview),
      configureQwen: qwenCredentials.configure,
    }, currentModel),
    promptForConnectionSetup,
    installAvailableTarsUpdate: () => installAvailableTarsUpdate(tarsDiagLine),
    runManualUpdateCheck,
    openRuntimeLog,
    onCopyContext: (value: CopyContext) => { lastCopyContext = value; },
    handleWebviewMessage: (webview: ChatSurface, msg: unknown) => webviewMessageController.handleWebviewMessage(webview, msg),
    stopWatchStream,
    disposeSurface,
    setDashboard: (webview: ChatSurface | undefined) => { dashboardWebview = webview; },
    log: tarsDiagLine,
  };
}

export type TarsApp = Awaited<ReturnType<typeof startTars>>;

export function stopTars(): void {
  killAllActiveProcessGroups("extension_deactivation"); stopWatchStream(); closeAllBrowserSessions();
  for (const ctrl of activeAborts.values()) {
    ctrl.abort();
  }
  activeAborts.clear();
  surfaceStates.clear();
  editorChatPanels.clear();
  if (backendProcess && !backendProcess.killed) {
    backendProcess.kill();
    backendProcess = undefined;
  }
}
