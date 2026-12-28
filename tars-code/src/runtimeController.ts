import type { ChildProcess } from "child_process";

import { host, type ChatSurface } from "./host";
import { resolveApiKey } from "./backendConfig";
import { backendContextMessage, backendScopeId } from "./backendSessionScope";
import { cancelWorkspaceBrowserSwitches } from "./browserSourceConfirmation";
import { closeExtensionBrowserSessions } from "./browserSession";

import { createCancellationCoordinator } from "./cancellationCoordinator";
import { cancelQueuedChatForSession } from "./chatRetryQueue";
import { assertValidStartupPolicy, executionPolicyStartupEnvelope, startupExecutionPolicy } from "./executionPolicy";
import type { SessionStatePayload, SessionSummary } from "./sessionMessages";
import { loadSessionHistoryCache, reconcileHistoryPayload, saveSessionHistoryCache } from "./sessionHistoryCache";
import { markWatchTerminalsDeliveredFromHistory, type SurfaceState } from "./watchState";
import { configuredModel, localBackend, spawnBackend } from "./localBackend";
import { mcpBridgeEnv } from "./mcpBridge";

const NEEDS_CONNECTION = "TARS needs a server address and access key. Enter them in Settings.";

export interface RuntimeControllerOptions {
  appPath: () => string;
  /** Where a release build keeps its server's settings and chats. */
  backendFolder: () => string;
  logConnectionConfig: () => void;
  surfaceState: (webview: ChatSurface) => SurfaceState;
  promptForConnectionSetup: (forceOpenSettings?: boolean) => Promise<boolean>;
  getLastSessionId: () => string | undefined;
  setGlobalSession: (sessionCookie: string, sessionId: string) => void;
  serverUrl: () => string;
  repositoryPathForSession: (sessionId: string | undefined) => string | undefined;
  reportRepositoryRemotes: (webview: ChatSurface) => Promise<void>;
  isLocalUrl: (url: string) => boolean;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  updateCookie: (res: Response, webview?: ChatSurface) => void;
  tarsDiagLine: (line: string) => void;
  checkTarsBuildVersion: (
    response: Response,
    expectedBuild: string,
    interactive: boolean,
    logLine: (line: string) => void,
  ) => Promise<"current" | "update" | "mismatch" | "unknown">;
  tarsBuild: string;
  setSurfaceSession: (webview: ChatSurface, sessionId: string) => void;
  persistLastSessionId: (sessionId: string) => void;
  setLastKnownSessions: (sessions: SessionSummary[]) => void;
  setWatchResumeCursor: (webview: ChatSurface, snapshot?: SessionStatePayload["live_stream"] | null) => void;
  buildLoadSessionMessage: (
    sessionId: string,
    state: SessionStatePayload,
    preserveProgress?: boolean,
  ) => Record<string, unknown>;
  getDashboardWebview: () => ChatSurface | undefined;
  startWatchStream: (webview: ChatSurface) => void;
  stopWatchStream: (webview?: ChatSurface) => void;
  killAllActiveProcessGroups: () => void;
  killActiveProcessGroupsForSession: (sessionId: string) => number;
  activeAborts: Map<string, AbortController>;
  getBackendProcess: () => ChildProcess | undefined;
  setBackendProcess: (process: ChildProcess | undefined) => void;
}

export interface RuntimeController {
  initPanel(webview: ChatSurface, background?: boolean): Promise<void>;
  checkHealth(webview: ChatSurface): Promise<void>;
  cancelChat(webview: ChatSurface): void;
  startBackend(): Promise<void>;
}

export function createRuntimeController(opts: RuntimeControllerOptions): RuntimeController {
  const INIT_PANEL_RETRY_DELAYS_MS = [2000, 4000, 8000, 15000, 30000];
  const INIT_PANEL_MAX_RETRIES = 12;
  const initPanelRetryTimers = new Map<ChatSurface, ReturnType<typeof setTimeout>>();
  const initPanelRetryAttempts = new Map<ChatSurface, number>();
  const cancellationCoordinator = createCancellationCoordinator();

  function postOffline(webview: ChatSurface, problem?: string): void {
    const backend = opts.isLocalUrl(opts.serverUrl()) ? localBackend(opts.appPath(), opts.backendFolder()) : undefined;
    const needsSetup = !problem && !!backend && !configuredModel(backend.folder);
    if (needsSetup) problem = "TARS needs a model before it can start.";
    else if (starting) problem ??= "Starting TARS…";
    webview.postMessage({
      type: "backendStatus", online: false, lastSessionId: opts.getLastSessionId(), problem, needsSetup,
      canStart: !problem && !!backend,
    });
  }

  /** The app starts its server once by itself. If that server stops later, the user decides. */
  let startedOnce = false;
  function startAtLaunch(error: unknown): void {
    const refused = ((error as Error).cause as NodeJS.ErrnoException | undefined)?.code === "ECONNREFUSED";
    if (startedOnce || !refused || !opts.isLocalUrl(opts.serverUrl())) return;
    const backend = localBackend(opts.appPath(), opts.backendFolder());
    if (!backend || !configuredModel(backend.folder)) return;
    startedOnce = true;
    startBackend().catch(problem => { void host().ui.error(String(problem)); });
  }

  function clearInitPanelRetry(webview: ChatSurface): void {
    const timer = initPanelRetryTimers.get(webview);
    if (timer) {
      clearTimeout(timer);
    }
    initPanelRetryTimers.delete(webview);
    initPanelRetryAttempts.delete(webview);
  }

  function scheduleInitPanelRetry(webview: ChatSurface, reason: string): void {
    const attempt = initPanelRetryAttempts.get(webview) ?? 0;
    if (attempt >= INIT_PANEL_MAX_RETRIES) {
      opts.tarsDiagLine(`initPanel: not retrying after ${attempt} attempts (${reason})`);
      return;
    }
    const delay = INIT_PANEL_RETRY_DELAYS_MS[Math.min(attempt, INIT_PANEL_RETRY_DELAYS_MS.length - 1)];
    initPanelRetryAttempts.set(webview, attempt + 1);
    const existing = initPanelRetryTimers.get(webview);
    if (existing) {
      clearTimeout(existing);
    }
    opts.tarsDiagLine(
      `initPanel: ${reason}; retrying in ${delay}ms (attempt ${attempt + 1}/${INIT_PANEL_MAX_RETRIES})`,
    );
    initPanelRetryTimers.set(
      webview,
      setTimeout(() => {
        initPanelRetryTimers.delete(webview);
        void initPanel(webview, true);
      }, delay),
    );
  }

  async function initPanel(webview: ChatSurface, background = false): Promise<void> {
    opts.logConnectionConfig();
    const stateForWebview = opts.surfaceState(webview);
    if (!background) {
      const configured = await opts.promptForConnectionSetup();
      if (!configured) {
        postOffline(webview, NEEDS_CONNECTION);
        return;
      }
    }

    // After an extension host restart, sessionCookie (in-memory) is cleared but
    // wsState persists. Restore the cookie so /api/state returns the right session.
    if (!stateForWebview.sessionCookie) {
      const lastSid = opts.getLastSessionId();
      if (lastSid) {
        stateForWebview.sessionCookie = `tars_session=${lastSid}`;
        stateForWebview.currentSessionId = lastSid;
        opts.setGlobalSession(stateForWebview.sessionCookie, lastSid);
        opts.tarsDiagLine(`initPanel: restored sessionCookie from wsState: ${lastSid}`);
      }
    }

    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    webview.postMessage(backendContextMessage(base));
    const activeSessionId = stateForWebview.currentSessionId || opts.getLastSessionId();
    const wsDir = opts.repositoryPathForSession(activeSessionId);
    const isRemote = !opts.isLocalUrl(base);
    const healthTimeouts = isRemote ? [8000, 12000, 15000] : [3000, 5000];
    opts.tarsDiagLine(`initPanel: GET ${base}/api/health (workspaceDir=${wsDir || "(none)"}, remote=${isRemote})`);
    try {
      let res: Response | undefined;
      for (let attempt = 0; attempt < healthTimeouts.length; attempt++) {
        try {
          res = await opts.nodeFetch(`${base}/api/health`, {
            signal: AbortSignal.timeout(healthTimeouts[attempt]),
            headers: opts.requestHeaders(webview),
          });
          break;
        } catch (err) {
          opts.tarsDiagLine(
            `health attempt ${attempt + 1}/${healthTimeouts.length} failed (timeout=${healthTimeouts[attempt]}ms): ${String(err)}`,
          );
          if (attempt === healthTimeouts.length - 1) {
            throw err;
          }
          await new Promise((resolve) => setTimeout(resolve, 1000));
        }
      }
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(res!, webview);
      opts.tarsDiagLine(`GET /api/health -> HTTP ${res!.status}`);
      if (!res!.ok) {
        postOffline(webview);
        scheduleInitPanelRetry(webview, `health returned HTTP ${res!.status}`);
        return;
      }
      void opts.checkTarsBuildVersion(res!, opts.tarsBuild, !background, opts.tarsDiagLine);

      await opts.reportRepositoryRemotes(webview);
      if (scope !== backendScopeId(opts.serverUrl())) return;

      const cachedHistory = activeSessionId ? await loadSessionHistoryCache(activeSessionId) : undefined;
      if (scope !== backendScopeId(opts.serverUrl())) return;
      const stateParams = new URLSearchParams();
      if (wsDir) {
        stateParams.set("workspace_dir", wsDir);
      }
      if (cachedHistory) {
        stateParams.set("known_history_length", String(cachedHistory.historyLength));
        stateParams.set("known_history_fingerprint", cachedHistory.fingerprint);
      }
      const stateQuery = stateParams.toString();
      const stateUrl = stateQuery ? `${base}/api/state?${stateQuery}` : `${base}/api/state`;
      let stateRes: Response;
      try {
        stateRes = await opts.nodeFetch(stateUrl, {
          headers: opts.requestHeaders(webview),
          signal: AbortSignal.timeout(60_000),
        });
      } catch (err) {
        if (scope !== backendScopeId(opts.serverUrl())) return;
        opts.tarsDiagLine(`/api/state request failed after health OK: ${String(err)}`);
        scheduleInitPanelRetry(webview, "/api/state request failed");
        return;
      }
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(stateRes, webview);
      if (stateRes.status === 401) {
        opts.tarsDiagLine("initPanel: the server refused the access key");
        postOffline(webview, resolveApiKey() ? "The server refused your access key. Enter it again in Settings." : NEEDS_CONNECTION);
        clearInitPanelRetry(webview);
        return;
      }
      webview.postMessage({ type: "backendStatus", online: true });
      if (!stateRes.ok) {
        const errBody = await stateRes.text().catch(() => "");
        if (scope !== backendScopeId(opts.serverUrl())) return;
        opts.tarsDiagLine(`/api/state -> HTTP ${stateRes.status} ${errBody.slice(0, 400)}`);
        scheduleInitPanelRetry(webview, `/api/state returned HTTP ${stateRes.status}`);
        return;
      }
      let state: SessionStatePayload;
      try {
        state = (await stateRes.json()) as SessionStatePayload;
      } catch (err) {
        if (scope !== backendScopeId(opts.serverUrl())) return;
        opts.tarsDiagLine(`/api/state JSON parse failed: ${String(err)}`);
        scheduleInitPanelRetry(webview, "/api/state JSON parse failed");
        return;
      }
      if (scope !== backendScopeId(opts.serverUrl())) return;
      if (state.session_id) {
        const prevSid = stateForWebview.currentSessionId;
        opts.setSurfaceSession(webview, state.session_id);
        stateForWebview.lastConfirmedSessionId = state.session_id;
        opts.persistLastSessionId(state.session_id);
        if (prevSid && prevSid !== state.session_id) {
          opts.tarsDiagLine(`initPanel: backend replaced cookie sid (${prevSid}) with workspace-scoped sid (${state.session_id})`);
        }
      }
      const cacheForReturned = cachedHistory && state.session_id === activeSessionId ? cachedHistory : undefined;
      const reconciled = reconcileHistoryPayload(state, cacheForReturned);
      state.history = reconciled.history;
      if (reconciled.entry && state.session_id) {
        await saveSessionHistoryCache(state.session_id, reconciled.entry);
      }
      if (scope !== backendScopeId(opts.serverUrl())) return;
      stateForWebview.lastKnownHistoryLength = reconciled.history.length;
      if (state.session_id) {
        markWatchTerminalsDeliveredFromHistory(stateForWebview, state.session_id, state.history);
      }
      opts.setLastKnownSessions(state.sessions || []);
      opts.setWatchResumeCursor(webview, state.live_stream || null);
      // Build once, send to BOTH webviews. The sidebar and the chat panel
      // each need the same loadSession snapshot — without the broadcast,
      // initPanel called for one would refresh that one only and the
      // other would stay stale (in particular the sidebar's task widget
      // and context inspector would freeze).
      const loadMessage = opts.buildLoadSessionMessage(
        state.session_id || "",
        state,
        background,
      );
      webview.postMessage(loadMessage);
      const dashboardWebview = opts.getDashboardWebview();
      if (dashboardWebview && dashboardWebview !== webview) {
        try {
          dashboardWebview.postMessage(loadMessage);
        } catch {
          /* webview disposed */
        }
      }
      opts.startWatchStream(webview);
      clearInitPanelRetry(webview);
    } catch (err) {
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.tarsDiagLine(`initPanel: health or unexpected error: ${String(err)}`);
      startAtLaunch(err);
      postOffline(webview);
      scheduleInitPanelRetry(webview, "backend unreachable");
    }
  }

  async function checkHealth(webview: ChatSurface): Promise<void> {
    opts.logConnectionConfig();
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const isRemote = !opts.isLocalUrl(base);
    const timeout = isRemote ? 10_000 : 3000;
    try {
      const res = await opts.nodeFetch(`${base}/api/health`, {
        signal: AbortSignal.timeout(timeout),
        headers: opts.requestHeaders(webview),
      });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(res, webview);
      opts.tarsDiagLine(`checkHealth: GET /api/health -> HTTP ${res.status}`);
      if (res.ok) {
        await initPanel(webview);
      } else {
        postOffline(webview);
      }
    } catch (err) {
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.tarsDiagLine(`checkHealth failed: ${String(err)}`);
      postOffline(webview);
    }
  }

  function cancelChat(webview: ChatSurface): void {
    const state = opts.surfaceState(webview);
    const sidAtCancel = state.currentSessionId;
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    cancelQueuedChatForSession(webview, sidAtCancel);
    const cancelKey = sidAtCancel || "__default__";
    const started = cancellationCoordinator.run(cancelKey, async () => {
      cancelWorkspaceBrowserSwitches(sidAtCancel);
      closeExtensionBrowserSessions(sidAtCancel);
      // Start the backend cancellation before local process cleanup. Killing a
      // process group can block the extension host long enough for a replacement
      // message to queue behind the still-running backend turn.
      const cancelPath = sidAtCancel
        ? `/api/sessions/${encodeURIComponent(sidAtCancel)}/cancel`
        : "/api/cancel";
      const cancelRequest = opts.nodeFetch(`${base}${cancelPath}`, {
        method: "POST",
        headers: { ...opts.requestHeaders(webview) },
        signal: AbortSignal.timeout(10_000),
      });

      opts.stopWatchStream(webview);
      if (sidAtCancel) {
        opts.killActiveProcessGroupsForSession(sidAtCancel);
      } else {
        opts.killAllActiveProcessGroups();
      }
      const ctrl = opts.activeAborts.get(cancelKey);
      if (ctrl) {
        ctrl.abort();
        opts.activeAborts.delete(cancelKey);
      }
      let cancelConfirmed = false;
      let sessionDraining = false;
      try {
        const response = await cancelRequest;
        if (scope !== backendScopeId(opts.serverUrl())) return;
        opts.updateCookie(response, webview);
        if (response.ok) {
          const result = await response.json() as { ok?: boolean; session_draining?: boolean };
          cancelConfirmed = result.ok === true;
          sessionDraining = cancelConfirmed && result.session_draining === true;
        }
        if (scope !== backendScopeId(opts.serverUrl())) return;
        if (!cancelConfirmed) {
          opts.tarsDiagLine(
            `cancelChat: backend rejected cancellation for sid=${sidAtCancel || "(none)"}: HTTP ${response.status}`,
          );
        }
      } catch (error) {
        if (scope === backendScopeId(opts.serverUrl())) opts.tarsDiagLine(
          `cancelChat: backend cancellation request failed for sid=${sidAtCancel || "(none)"}: ${String(error)}`,
        );
      } finally {
        if (scope === backendScopeId(opts.serverUrl())) {
          webview.postMessage({
            type: "chatCancelled", sessionId: sidAtCancel || "", confirmed: cancelConfirmed, sessionDraining,
          });
        }
        if (scope === backendScopeId(opts.serverUrl()) && opts.surfaceState(webview).currentSessionId === sidAtCancel) {
          opts.startWatchStream(webview);
        }
      }
    });
    if (!started) {
      opts.tarsDiagLine(`cancelChat: coalesced duplicate cancellation for sid=${sidAtCancel || "(none)"}`);
    }
  }

  let starting: Promise<void> | undefined;

  function startBackend(): Promise<void> {
    starting ??= runBackend().finally(() => { starting = undefined; });
    return starting;
  }

  /** Stops the server this app started, and waits until its port is free. */
  async function stopOwnBackend(): Promise<void> {
    const running = opts.getBackendProcess();
    if (!running) return;
    const exited = new Promise(resolve => running.once("exit", resolve));
    opts.setBackendProcess(undefined);
    running.kill();
    await exited;
  }

  async function runBackend(): Promise<void> {
    assertValidStartupPolicy();
    const backend = localBackend(opts.appPath(), opts.backendFolder());
    if (!backend) {
      opts.tarsDiagLine("startBackend: no local backend found");
      void host().ui.error("TARS found no server to start. Create a .venv in your TARS clone, or choose the clone's folder in Settings, under This app.");
      return;
    }
    if (!configuredModel(backend.folder)) {
      void host().ui.error("TARS needs a model first. Choose Set Up TARS in the Help menu.");
      return;
    }
    startedOnce = true;
    await stopOwnBackend();
    const log = host().ui.createLog("TARS Backend");
    opts.tarsDiagLine(`startBackend: starting ${backend.command} in ${backend.folder}`);
    // Its stdin closes when this app is gone, even after a crash. The server then stops by itself.
    const child = spawnBackend(
      backend, ["serve", "--stop-with-parent", "--prefer-env-file", "--port", new URL(opts.serverUrl()).port || "80"],
      {
        TARS_EXECUTION_POLICY_STARTUP: executionPolicyStartupEnvelope(),
        // A restrictive policy has no way to approve one MCP call.
        ...startupExecutionPolicy.configured ? {} : await mcpBridgeEnv(),
      },
    );
    opts.setBackendProcess(child);
    let lastLine = "";
    const record = (data: Buffer) => {
      const text = data.toString().trimEnd();
      lastLine = text.split("\n").pop() || lastLine;
      log.appendLine(text);
    };
    child.stdout.on("data", record);
    child.stderr.on("data", record);
    let ready = false;
    let stopped = false;
    const onStop = (reason: string) => {
      if (stopped) return;
      stopped = true;
      log.appendLine(reason);
      opts.tarsDiagLine(`startBackend: ${reason}`);
      if (opts.getBackendProcess() !== child) return;
      opts.setBackendProcess(undefined);
      // It stopped by itself, so tell the user now and not at the next message.
      const dashboard = opts.getDashboardWebview();
      if (ready && dashboard) void checkHealth(dashboard);
    };
    child.on("error", error => { lastLine = String(error); onStop(lastLine); });
    child.on("exit", code => onStop(`The backend stopped with code ${code}`));

    for (let attempt = 0; attempt < 120 && !stopped; attempt++) {
      await new Promise((resolve) => setTimeout(resolve, 500));
      try {
        const res = await opts.nodeFetch(`${opts.serverUrl()}/api/health`, {
          signal: AbortSignal.timeout(2000),
          headers: opts.requestHeaders(),
        });
        ready = res.ok;
        if (ready) break;
      } catch {
        /* not up yet */
      }
    }
    if (stopped) void host().ui.error(`TARS could not start its server. ${lastLine}`);
    const dashboardWebview = opts.getDashboardWebview();
    if (dashboardWebview) await checkHealth(dashboardWebview);
  }

  return {
    initPanel,
    checkHealth,
    cancelChat,
    startBackend,
  };
}
