import { executeBrowserToolInSession } from "./browserAutomation";
import { browserState, recordBrowserSource, type BrowserState } from "./browserSession";
import { ExtensionBrowserBridge } from "./extensionBrowserBridge";
import { assertExtensionBrowserTool, extensionActionNeedsConfirmation } from "./extensionBrowserActions";
import { executionTimeoutMsForCall } from "./remoteToolExecutionWatchdog";

async function connectExtension(state: BrowserState): Promise<string> {
  if (state.extension && !state.extension.isClosed) return state.extension.connect();
  recordBrowserSource(state, "extension");
  const previousChrome = state.chrome;
  const previousCdp = state.cdpBrowser;
  const previousPage = state.workspaceSelected ? state.activePage : undefined;
  state.extensionSelected = true;
  state.workspaceSelected = false;
  state.requiresReconnect = true;
  state.chrome = state.cdpBrowser = state.browserContext = state.activePage = state.browserInit = undefined;
  state.activeCdpEndpoint = state.selectedChromeTab = undefined;
  state.consoleLines = [];
  state.networkLines = [];
  const bridge = new ExtensionBrowserBridge(() => {
    if (state.extension === bridge) state.requiresReconnect = true;
  });
  state.extension = bridge;
  previousChrome?.close();
  void previousCdp?.close().catch(() => undefined);
  void previousPage?.close().catch(() => undefined);
  return bridge.connect();
}

async function executeInSession(
  state: BrowserState, name: string, args: Record<string, any>, workspaceDir: string,
  sessionId: string | undefined, confirmWorkspaceSwitch?: () => Promise<boolean>,
  verifyActive?: () => Promise<boolean>,
): Promise<string> {
  if (name === "browser_connect" && args.source === "extension") {
    if (!sessionId) throw new Error("BLOCKED: Extension pairing requires an explicit browser session.");
    if (Object.keys(args).some(key => !["source", "timeout_class", "timeout_seconds"].includes(key))) {
      throw new Error("BLOCKED: Extension pairing does not accept endpoints or profile arguments.");
    }
    return connectExtension(state);
  }
  if (name === "browser_connect") {
    // Source selection is explicit. Close the listener only after its replacement
    // succeeds; a rejected candidate cannot discard pending/active pairing.
    const result = await executeBrowserToolInSession(state, name, args, workspaceDir, confirmWorkspaceSwitch);
    if (!state.requiresReconnect && (state.workspaceSelected || state.chrome || state.activeCdpEndpoint)) {
      state.extension?.close("The browser source changed. No extension action was retried.");
      state.extension = undefined;
      state.extensionSelected = false;
      state.requiresReconnect = false;
    }
    return result;
  }
  if (state.extensionSelected) {
    assertExtensionBrowserTool(name);
    const bridge = state.extension;
    if (!bridge || bridge.isClosed) throw new Error("TARS for Chrome disconnected. Reconnect explicitly; no other browser source was used.");
    const confirms = extensionActionNeedsConfirmation(name);
    // Chrome confirms the resolved target; navigation/open still authorizes before acting.
    const timeout = Math.min(executionTimeoutMsForCall({ name, args, call_id: "" }), confirms ? 35_000 : 29_000);
    return bridge.execute(name, args, timeout, verifyActive);
  }
  if (name === "browser_navigate" && args.tab_id !== undefined) {
    throw new Error("BLOCKED: Navigation tab_id is supported only by managed Chrome. No tab was opened or navigated.");
  }
  return executeBrowserToolInSession(state, name, args, workspaceDir, confirmWorkspaceSwitch);
}

export async function executeBrowserTool(
  name: string, args: Record<string, any>, workspaceDir: string, sessionId?: string,
  confirmWorkspaceSwitch?: () => Promise<boolean>, verifyActive?: () => Promise<boolean>,
): Promise<string> {
  const state = browserState(workspaceDir, sessionId);
  const generation = state.extensionGeneration;
  const extensionExecution = state.extensionSelected || (name === "browser_connect" && args.source === "extension");
  const execute = async () => {
    const sharedTabExecution = extensionExecution || state.extensionSelected;
    if (sharedTabExecution && state.extensionGeneration !== generation) {
      throw new Error("The browser session stopped; this queued action was not dispatched.");
    }
    if (sharedTabExecution && (!verifyActive || !(await verifyActive()))) {
      throw new Error("BLOCKED: The shared-tab execution is no longer authorized.");
    }
    if (sharedTabExecution && state.extensionGeneration !== generation) {
      throw new Error("The browser session stopped; no action was dispatched.");
    }
    return executeInSession(state, name, args, workspaceDir, sessionId, confirmWorkspaceSwitch, verifyActive);
  };
  const run = state.pending?.then(execute, execute) || execute();
  state.pending = run.then(() => undefined, () => undefined);
  return run;
}
