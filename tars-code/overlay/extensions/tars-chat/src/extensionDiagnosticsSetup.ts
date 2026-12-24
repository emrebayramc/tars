import { host, type HostContext } from "./host";

import { startEventLoopMonitor } from "./eventLoopMonitor";
import { applyOAuthBrowserSettings, startMemoryTelemetry, type MemoryTelemetryOptions } from "./extensionDiagnostics";

export function registerExtensionDiagnostics(context: HostContext, options: MemoryTelemetryOptions): void {
  applyOAuthBrowserSettings();
  context.subscriptions.push(
    host().settings.onDidChange(affects => {
      if (
        affects("oauthBrowserApp")
        || affects("oauthChromeProfileDirectory")
        || affects("oauthChromeUserDataDir")
      ) {
        applyOAuthBrowserSettings();
      }
    }),
  );
  startMemoryTelemetry(context, options);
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
