import * as vscode from "vscode";

import { startEventLoopMonitor } from "./eventLoopMonitor";
import { registerExecutionStorage } from "./executionStorageUi";
import { applyOAuthBrowserSettings, startMemoryTelemetry, type MemoryTelemetryOptions } from "./extensionDiagnostics";

export function registerExtensionDiagnostics(context: vscode.ExtensionContext, options: MemoryTelemetryOptions): void {
  applyOAuthBrowserSettings();
  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration(event => {
      if (
        event.affectsConfiguration("tars.oauthBrowserApp")
        || event.affectsConfiguration("tars.oauthChromeProfileDirectory")
        || event.affectsConfiguration("tars.oauthChromeUserDataDir")
      ) {
        applyOAuthBrowserSettings();
      }
    }),
  );
  startMemoryTelemetry(context, options);
  registerExecutionStorage(context, options.tarsDiagLine);
  const eventLoopMonitor = startEventLoopMonitor({
    onStall: ({ lagMs, cpuMs, cpuRatio, cause }) => {
      const explanation = cause === "blocked"
        ? "this extension host ran work without yielding; find the synchronous call"
        : cause === "starved"
          ? "this extension host was descheduled by the OS (host CPU/memory pressure); not an extension bug"
          : "partly this extension host's own work, partly OS descheduling";
      options.tarsDiagLine(
        `event loop stalled for ${Math.round(lagMs)}ms (cpu=${Math.round(cpuMs)}ms, ` +
          `ratio=${cpuRatio.toFixed(2)}, cause=${cause}): ${explanation}; ` +
          "UI actions (Stop, session switch) queued during this window",
      );
    },
  });
  context.subscriptions.push({ dispose: () => eventLoopMonitor.dispose() });
}
