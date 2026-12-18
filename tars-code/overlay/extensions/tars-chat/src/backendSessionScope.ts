import * as fs from "fs";
import { createHash, scryptSync } from "crypto";
import * as vscode from "vscode";

import { backendModeForUrl, onDidChangeApiKey, resolveApiKey } from "./backendConfig";
import { clearQueuedChatForBackend } from "./chatRetryQueue";
import { closeExtensionBrowserSessions } from "./browserSession";
import { buildLoadSessionMessage, emptyLoadSessionMessage, type SessionStatePayload, type SessionSummary } from "./sessionMessages";
import { emptyWatchCursor, type SurfaceState } from "./watchState";

const SCOPE_KEY_BYTES = 32;
const SCOPE_SALT_PREFIX = "tars-backend-scope-v1:";
const MAX_SCOPE_URLS = 16;
let cachedApiKey: string | undefined;
const scopeByUrl = new Map<string, string>();

export function backendScopeId(url: string): string {
  const apiKey = resolveApiKey();
  if (apiKey !== cachedApiKey) {
    cachedApiKey = apiKey;
    scopeByUrl.clear();
  }
  const cached = scopeByUrl.get(url);
  if (cached) return cached;
  const derived = scryptSync(apiKey, `${SCOPE_SALT_PREFIX}${url}`, SCOPE_KEY_BYTES).toString("hex");
  if (scopeByUrl.size >= MAX_SCOPE_URLS) {
    const oldest = scopeByUrl.keys().next().value;
    if (oldest !== undefined) scopeByUrl.delete(oldest);
  }
  scopeByUrl.set(url, derived);
  return derived;
}

export function matchingLegacyBackendScope(url: string, storedScopes: unknown): string | undefined {
  if (!Array.isArray(storedScopes) || !storedScopes.some(scope => typeof scope === "string" && scope.length === 64)) {
    return undefined;
  }
  const current = backendScopeId(url);
  const candidates = storedScopes.filter(scope => typeof scope === "string" && scope.length === 64 && scope !== current);
  if (!candidates.length) return undefined;
  const legacy = createHash("sha256").update(JSON.stringify([url, resolveApiKey()])).digest("hex");
  return candidates.includes(legacy) ? legacy : undefined;
}

export function backendContextMessage(url: string): Record<string, unknown> {
  // Only opaque identifiers leave the extension host, never the key or its input tuple.
  return {
    type: "backendContext",
    backendEnvironment: backendModeForUrl(url),
    backendScope: backendScopeId(url),
  };
}

const lastSessionKey = (scope: string): string => `tars.lastSessionByBackend.${scope}`;

export function backendLastSessionId(state: vscode.Memento | undefined, url: string): string | undefined {
  const current = state?.get<string>(lastSessionKey(backendScopeId(url)));
  // An explicitly cleared current entry must not fall back to an old session.
  if (current !== undefined || !state) return current;
  const legacy = matchingLegacyBackendScope(url, state.keys()
    .filter(key => key.startsWith("tars.lastSessionByBackend."))
    .map(key => key.slice("tars.lastSessionByBackend.".length)));
  return legacy ? state.get<string>(lastSessionKey(legacy)) : undefined;
}

export async function persistBackendLastSessionId(
  state: vscode.Memento | undefined, url: string, id: string,
): Promise<void> {
  if (!state) return;
  const currentKey = lastSessionKey(backendScopeId(url));
  const legacy = matchingLegacyBackendScope(url, state.keys()
    .filter(key => key.startsWith("tars.lastSessionByBackend."))
    .map(key => key.slice("tars.lastSessionByBackend.".length)));
  await state.update(currentKey, id);
  if (legacy) await state.update(lastSessionKey(legacy), undefined);
}

function isDirectory(path: string): boolean {
  try {
    return fs.statSync(path).isDirectory();
  } catch {
    return false;
  }
}

export function backendScopedRepositories(
  url: string, repositories: SessionStatePayload["repositories"],
): SessionStatePayload["repositories"] {
  const environment = backendModeForUrl(url);
  if (environment !== "local") return repositories || [];
  return (repositories || []).map(repository => ({
    ...repository,
    unavailable: !!repository.path && !isDirectory(repository.path),
  }));
}

export function backendScopedLoadSessionMessage(
  url: string, sessionId: string, payload: SessionStatePayload, background = false,
): Record<string, unknown> {
  const message = buildLoadSessionMessage(sessionId, payload, background);
  return {
    ...message,
    backendEnvironment: backendModeForUrl(url),
    backendScope: backendScopeId(url),
    repositories: Array.isArray(payload.repositories)
      ? backendScopedRepositories(url, payload.repositories) : undefined,
  };
}

export function backendScopedEmptyLoadSessionMessage(
  url: string, sessionId: string, sessions: SessionSummary[], loading = false,
): Record<string, unknown> {
  return {
    ...emptyLoadSessionMessage(sessionId, sessions, loading),
    backendEnvironment: backendModeForUrl(url),
    backendScope: backendScopeId(url),
  };
}

export async function resetBackendSessionScope(options: {
  url: string;
  activeAborts: Map<string, AbortController>;
  surfaceStates: Map<vscode.Webview, SurfaceState>;
  editorChatPanels: Set<vscode.WebviewPanel>;
  stopWatchStream: () => void;
  setLastKnownSessions: (sessions: SessionSummary[]) => void;
  clearGlobal: () => void;
}): Promise<void> {
  closeExtensionBrowserSessions();
  const interrupted = options.activeAborts.size;
  for (const abort of options.activeAborts.values()) abort.abort();
  options.activeAborts.clear();
  options.stopWatchStream();
  let paused = 0;
  for (const webview of options.surfaceStates.keys()) paused += clearQueuedChatForBackend(webview);
  for (const state of options.surfaceStates.values()) {
    state.sessionCookie = undefined;
    state.currentSessionId = undefined;
    state.lastConfirmedSessionId = undefined;
    state.lastKnownHistoryLength = 0;
    state.watchResumeCursor = emptyWatchCursor();
    state.chatStreamOwnsLiveEvents = false;
    state.watchDeliveredTerminalKeys = [];
  }
  options.clearGlobal();
  options.setLastKnownSessions([]);
  for (const panel of options.editorChatPanels) panel.title = "TARS Chat";
  for (const webview of options.surfaceStates.keys()) {
    void webview.postMessage(backendContextMessage(options.url));
  }
  if (interrupted) {
    void vscode.window.showWarningMessage(
      "Backend changed during an active turn. The previous stream was detached; its outcome on that backend is unknown.",
    );
  }
  if (paused) {
    void vscode.window.showWarningMessage(
      `${paused} backend-unavailable message${paused === 1 ? " was" : "s were"} paused. Review the previous backend's queue before sending again.`,
    );
  }
}

export function createBackendScopeLifecycle(options: {
  serverUrl: () => string;
  reset: () => Promise<void>;
  webviews: () => vscode.Webview[];
  initPanel: (webview: vscode.Webview) => Promise<void>;
  log: (message: string) => void;
}): { synchronize: () => Promise<void>; listen: () => vscode.Disposable } {
  let currentScope = backendScopeId(options.serverUrl());
  let pending: Promise<void> | undefined;

  async function synchronize(): Promise<void> {
    const nextScope = backendScopeId(options.serverUrl());
    if (nextScope === currentScope) {
      await pending;
      return;
    }
    currentScope = nextScope;
    const refresh = (async () => {
      await options.reset();
      if (nextScope !== currentScope) return;
      const results = await Promise.allSettled(options.webviews().map(webview => options.initPanel(webview)));
      for (const result of results) {
        if (result.status === "rejected") options.log(`Backend refresh failed: ${String(result.reason)}`);
      }
    })();
    pending = refresh;
    try {
      await refresh;
    } finally {
      if (pending === refresh) pending = undefined;
    }
  }

  function listen(): vscode.Disposable {
    currentScope = backendScopeId(options.serverUrl());
    const sync = () => {
      void synchronize().catch(error => options.log(`Backend scope change failed: ${String(error)}`));
    };
    return vscode.Disposable.from(
      vscode.workspace.onDidChangeConfiguration(event => {
        if (event.affectsConfiguration("tars.serverUrl")) sync();
      }),
      onDidChangeApiKey(sync),
    );
  }

  return { synchronize, listen };
}
