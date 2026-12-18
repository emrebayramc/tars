import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";
import type { ChromeTabConnection } from "./chromeTabConnection";
import type { ExtensionBrowserBridge } from "./extensionBrowserBridge";

export interface BrowserState {
  sessionId?: string;
  extension?: ExtensionBrowserBridge;
  extensionSelected?: boolean;
  extensionGeneration: number;
  connectionMarker?: string;
  workspaceSelected?: boolean;
  chrome?: ChromeTabConnection;
  selectedChromeTab?: string;
  browserContext?: any;
  cdpBrowser?: any;
  activeCdpEndpoint?: string;
  activePage?: any;
  browserInit?: Promise<any>;
  requiresReconnect?: boolean;
  attachedPages: WeakSet<object>;
  tabIds: WeakMap<object, string>;
  consoleLines: string[];
  networkLines: string[];
  pending?: Promise<void>;
}

const sessions = new Map<string, BrowserState>();
const workspaceContexts = new Map<string, Promise<any>>();

export function browserState(workspaceDir: string, sessionId?: string): BrowserState {
  const key = `${path.resolve(workspaceDir)}\0${sessionId || ""}`;
  let state = sessions.get(key);
  if (!state) {
    const connectionMarker = sessionId
      ? path.join(path.resolve(workspaceDir), ".tars", "browser-connections",
        `${crypto.createHash("sha256").update(sessionId).digest("hex")}.source`)
      : undefined;
    state = {
      sessionId,
      extensionGeneration: 0,
      connectionMarker,
      requiresReconnect: connectionMarker ? fs.existsSync(connectionMarker) : false,
      attachedPages: new WeakSet(),
      tabIds: new WeakMap(),
      consoleLines: [],
      networkLines: [],
    };
    sessions.set(key, state);
  }
  return state;
}

export function recordBrowserSource(state: BrowserState, source: "chrome" | "workspace" | "extension"): void {
  if (!state.connectionMarker) return;
  if (source === "workspace") {
    fs.rmSync(state.connectionMarker, { force: true });
  } else {
    fs.mkdirSync(path.dirname(state.connectionMarker), { recursive: true });
    fs.writeFileSync(state.connectionMarker, `${source}\n`);
  }
}

export async function loadChromium() {
  return (await import("playwright-core")).chromium;
}

async function launchWorkspace(directory: string) {
  const profile = path.join(directory, ".tars", "browser-profile");
  fs.mkdirSync(profile, { recursive: true });
  const chromium = await loadChromium();
  const options = { headless: false, viewport: { width: 1280, height: 900 } };
  try {
    return await chromium.launchPersistentContext(profile, { ...options, channel: "chrome" });
  } catch {
    return chromium.launchPersistentContext(profile, options);
  }
}

export function workspaceContext(workspaceDir: string) {
  const directory = path.resolve(workspaceDir);
  let pending = workspaceContexts.get(directory);
  if (!pending) {
    pending = launchWorkspace(directory);
    workspaceContexts.set(directory, pending);
    const forget = () => {
      if (workspaceContexts.get(directory) === pending) workspaceContexts.delete(directory);
    };
    pending.then(context => context.on("close", forget), forget);
  }
  return pending;
}

export function closeExtensionBrowserSessions(sessionId?: string): void {
  for (const state of sessions.values()) {
    if (sessionId !== undefined && state.sessionId !== sessionId) continue;
    state.extensionGeneration++;
    state.extension?.close("The editor browser session stopped. Reconnect explicitly; no action was retried.");
    if (state.extensionSelected) state.requiresReconnect = true;
  }
}

export function closeAllBrowserSessions(): void {
  closeExtensionBrowserSessions();
  for (const state of sessions.values()) {
    state.chrome?.close();
    void state.cdpBrowser?.close?.().catch(() => undefined);
  }
  sessions.clear();
  for (const pending of workspaceContexts.values()) {
    void pending.then(context => context.close?.()).catch(() => undefined);
  }
  workspaceContexts.clear();
}
