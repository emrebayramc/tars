import * as path from "path";
import { host, type HostContext } from "./host";
import { createMemoryLedger, MEMORY_LEDGER_INTERVAL_MS } from "./memoryLedger";

export interface MemoryTelemetryOptions {
  getActiveAbortCount: () => number;
  getEditorPanelCount: () => number;
  getSurfaceCount: () => number;
  tarsDiagLine: (line: string) => void;
}

export function startMemoryTelemetry(context: HostContext, opts: MemoryTelemetryOptions): void {
  // A bounded JSONL ledger records the whole IDE process family, not just this
  // extension host, so memory changes can be compared across releases.
  const ledger = createMemoryLedger(path.join(context.storagePath, "memory-ledger.jsonl"));
  const WARN_THRESHOLDS_MIB = [1536, 2048, 2560];
  const tripped = new Set<number>();
  const sample = () => {
    const m = process.memoryUsage();
    const rssMib = Math.round(m.rss / (1024 * 1024));
    const heapUsedMib = Math.round(m.heapUsed / (1024 * 1024));
    const heapTotalMib = Math.round(m.heapTotal / (1024 * 1024));
    const extMib = Math.round(m.external / (1024 * 1024));
    const surfaces = opts.getSurfaceCount();
    const panels = opts.getEditorPanelCount();
    const aborts = opts.getActiveAbortCount();
    void ledger.sample({
      extensionHost: {
        pid: process.pid,
        rssBytes: m.rss,
        heapUsedBytes: m.heapUsed,
        heapTotalBytes: m.heapTotal,
        externalBytes: m.external,
      },
      surfaces,
      panels,
      activeAborts: aborts,
    });
    opts.tarsDiagLine(
      `memstat: rss=${rssMib}MiB heap=${heapUsedMib}/${heapTotalMib}MiB ext=${extMib}MiB `
      + `surfaces=${surfaces} panels=${panels} aborts=${aborts}`,
    );
    for (const t of WARN_THRESHOLDS_MIB) {
      if (heapUsedMib >= t && !tripped.has(t)) {
        tripped.add(t);
        opts.tarsDiagLine(`memstat WARNING: heap crossed ${t} MiB — likely leak; full memstat above`);
      }
    }
  };
  sample();
  const timer = setInterval(sample, MEMORY_LEDGER_INTERVAL_MS);
  context.subscriptions.push({ dispose: () => clearInterval(timer) });
}

export function applyOAuthBrowserSettings(): void {
  const { settings } = host();
  const mappings: Array<[string, string]> = [
    ["oauthBrowserApp", "TARS_OAUTH_BROWSER_APP"],
    ["oauthChromeProfileDirectory", "TARS_OAUTH_CHROME_PROFILE_DIRECTORY"],
    ["oauthChromeUserDataDir", "TARS_OAUTH_CHROME_USER_DATA_DIR"],
  ];
  for (const [setting, envName] of mappings) {
    const value = (settings.get<string>(setting) || "").trim();
    if (value) {
      process.env[envName] = value;
    } else {
      delete process.env[envName];
    }
  }
}
