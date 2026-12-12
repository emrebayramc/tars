import * as vscode from "vscode";

import type { TarsUpdateStatus } from "./updateIndicator";

interface CreateRunManualUpdateCheckOptions {
  activeChatWebview: () => vscode.Webview | undefined;
  nodeFetch: typeof globalThis.fetch;
  serverUrl: () => string;
  requestHeaders: (webview?: vscode.Webview) => Record<string, string>;
  updateCookie: (res: Response, webview?: vscode.Webview) => void;
  checkTarsBuildVersion: (res: Response, expected: string, manual: boolean, diag: (line: string) => void) => Promise<TarsUpdateStatus>;
  checkTarsReleaseManifest: (expected: string, manual: boolean, diag: (line: string) => void, fetchImpl?: typeof globalThis.fetch) => Promise<TarsUpdateStatus>;
  tarsBuild: string;
  tarsDiagLine: (line: string) => void;
}

export function createRunManualUpdateCheck(opts: CreateRunManualUpdateCheckOptions): () => Promise<void> {
  return async () => {
    const webview = opts.activeChatWebview();
    let backendStatus: TarsUpdateStatus = "unknown";
    try {
      const res = await opts.nodeFetch(`${opts.serverUrl()}/api/health`, {
        signal: AbortSignal.timeout(8000),
        headers: opts.requestHeaders(webview),
      });
      opts.updateCookie(res, webview);
      if (res.ok) {
        backendStatus = await opts.checkTarsBuildVersion(res, opts.tarsBuild, true, opts.tarsDiagLine);
      } else {
        opts.tarsDiagLine(`manual update backend check returned HTTP ${res.status}`);
      }
    } catch (err) {
      opts.tarsDiagLine(`manual update backend check failed: ${String(err)}`);
    }

    const releaseStatus = await opts.checkTarsReleaseManifest(opts.tarsBuild, true, opts.tarsDiagLine, opts.nodeFetch);
    if (backendStatus === "update" || releaseStatus === "update") {
      return;
    }
    if (backendStatus === "current" || releaseStatus === "current") {
      void vscode.window.showInformationMessage("TARS is up to date.");
    } else {
      void vscode.window.showInformationMessage("Could not verify TARS update status. Check the backend connection and try again.");
    }
  };
}
