import type * as vscode from "vscode";

import type { SurfaceState } from "./watchState";

export interface ExtensionConnectionOptions {
  getSessionCookie: () => string | undefined;
  getCurrentSessionId: () => string | undefined;
  surfaceState: (webview: vscode.Webview) => SurfaceState;
  setGlobalSession: (cookie: string, sessionId: string) => void;
  persistLastSessionId: (sessionId: string) => void;
  resolveApiKey: () => string | undefined;
}

export function createExtensionConnection(options: ExtensionConnectionOptions) {
  function requestHeaders(webview?: vscode.Webview): Record<string, string> {
    const headers: Record<string, string> = {};
    const cookie = webview ? options.surfaceState(webview).sessionCookie : options.getSessionCookie();
    if (cookie) headers.Cookie = cookie;
    const apiKey = options.resolveApiKey();
    if (apiKey) {
      headers.Authorization = `Bearer ${apiKey}`;
      headers["X-Tool-Execution"] = "remote";
      headers["X-Tars-Tool-Result-Schema"] = "1";
      headers["X-Tars-Remote-Tools"] = JSON.stringify({
        version: 1,
        tools: [
          "CheckoutCommand", "GetPullRequestSnapshot", "GetPullRequestReviewHistory",
          "GetPullRequestFile", "Shell", "Read", "ViewImage", "Write", "Delete",
          "MultiFileBulkStrReplace", "Grep", "Glob", "FileOutline", "WebFetch",
          "WebSearch", "GenerateImage", "GenerateVideo", "GenerateNarration",
          "GenerateSpeech", "ReadLints", "MCPListTools", "MCPCallTool",
          "ManageMCPServers", "SemanticSearch", "browser_connect", "browser_tabs",
          "browser_select_tab", "browser_navigate", "browser_click", "browser_type",
          "browser_scroll", "browser_snapshot", "browser_screenshot",
          "browser_download", "browser_console", "browser_network",
        ],
      });
    }
    return headers;
  }

  function currentToolExecutionSessionId(webview?: vscode.Webview): string {
    const state = webview ? options.surfaceState(webview) : undefined;
    const sessionId = ((state?.currentSessionId ?? options.getCurrentSessionId()) || "").trim();
    if (sessionId) return sessionId;
    const cookie = state?.sessionCookie || options.getSessionCookie() || "";
    return cookie.match(/tars_session=([^;]+)/)?.[1] || "";
  }

  function updateCookie(response: Response, webview?: vscode.Webview): void {
    const setCookie = response.headers.get("set-cookie");
    const sessionId = setCookie?.match(/tars_session=([^;]+)/)?.[1];
    if (!setCookie || !sessionId) return;
    if (webview) {
      const state = options.surfaceState(webview);
      state.sessionCookie = setCookie.match(/tars_session=[^;]+/)?.[0];
      state.currentSessionId = sessionId;
    }
    const cookie = setCookie.match(/tars_session=[^;]+/)?.[0];
    if (cookie) options.setGlobalSession(cookie, sessionId);
    options.persistLastSessionId(sessionId);
  }

  return { currentToolExecutionSessionId, requestHeaders, updateCookie };
}
