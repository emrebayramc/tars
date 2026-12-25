import { host, type ChatSurface } from "./host";

import { forgetUpdateNotices, type TarsUpdateStatus } from "./updateIndicator";

interface CreateRunManualUpdateCheckOptions {
  activeChatWebview: () => ChatSurface | undefined;
  nodeFetch: typeof globalThis.fetch;
  serverUrl: () => string;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  updateCookie: (res: Response, webview?: ChatSurface) => void;
  checkTarsBuildVersion: (res: Response, expected: string, manual: boolean, diag: (line: string) => void) => Promise<TarsUpdateStatus>;
  checkTarsReleaseManifest: (expected: string, manual: boolean, diag: (line: string) => void, fetchImpl?: typeof globalThis.fetch) => Promise<TarsUpdateStatus>;
  tarsBuild: string;
  tarsDiagLine: (line: string) => void;
}

export function createRunManualUpdateCheck(opts: CreateRunManualUpdateCheckOptions): () => Promise<void> {
  return async () => {
    forgetUpdateNotices();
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
    if (!host().settings.get<string>("releaseManifestUrl")) {
      void host().ui.info("The check for updates is turned off in settings.json.");
    } else if (releaseStatus === "current") {
      void host().ui.info("TARS is up to date.");
    } else {
      void host().ui.info("Could not check for updates. Check your internet connection and try again.");
    }
  };
}
