import * as vscode from "vscode";

import { backendScopeId } from "./backendSessionScope";

export function createExecutionSessionStarter(options: {
  defaultRepositoryPath: () => string | undefined;
  serverUrl: () => string;
  requestHeaders: (webview: vscode.Webview) => Record<string, string>;
  nodeFetch: typeof fetch;
  updateCookie: (response: Response, webview: vscode.Webview) => void;
  hydrateSessionRepository: (sessionId: string, path: string) => void;
}): (webview: vscode.Webview) => Promise<string> {
  return async webview => {
    const root = options.defaultRepositoryPath();
    if (!root) throw new Error("BLOCKED: select a local repository first");
    const base = options.serverUrl();
    const scope = backendScopeId(base);
    const response = await options.nodeFetch(`${base}/api/sessions/new`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...options.requestHeaders(webview) },
      redirect: "error",
      body: JSON.stringify({ workspace_dir: root }),
      signal: AbortSignal.timeout(15000),
    });
    if (scope !== backendScopeId(options.serverUrl())) throw new Error("Backend changed during session creation");
    options.updateCookie(response, webview);
    if (!response.ok) throw new Error("BLOCKED: authenticated session creation failed");
    const value = await response.json() as { session_id?: string };
    if (scope !== backendScopeId(options.serverUrl())) throw new Error("Backend changed during session creation");
    if (!value.session_id) throw new Error("BLOCKED: missing authenticated session identity");
    options.hydrateSessionRepository(value.session_id, root);
    return value.session_id;
  };
}
