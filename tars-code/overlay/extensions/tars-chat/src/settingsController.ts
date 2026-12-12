import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";
import { resolveApiKey, storeApiKey } from "./backendConfig";
import { backendScopeId } from "./backendSessionScope";

export interface CreateSettingsControllerOptions {
  serverUrl: () => string;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: vscode.Webview) => Record<string, string>;
  updateCookie: (res: Response, webview?: vscode.Webview) => void;
  formatError: (err: unknown) => string;
  tarsDiagLine: (line: string) => void;
  initPanel: (webview: vscode.Webview, background?: boolean) => Promise<void>;
  resetSessionState: () => Promise<void>;
  canSwitchBackend: () => boolean;
  qwenCredentials: {
    configured: () => Promise<boolean>;
    base: () => Promise<string>;
    update: (base: string, key: string, clear: boolean) => Promise<void>;
  };
}

export interface SettingsController {
  loadSettings(webview: vscode.Webview): Promise<void>;
  saveSettings(webview: vscode.Webview, settings: Record<string, string>): Promise<void>;
  loadUserRules(webview: vscode.Webview): Promise<void>;
  saveUserRules(webview: vscode.Webview, text: string): Promise<void>;
}

export function createSettingsController(opts: CreateSettingsControllerOptions): SettingsController {
  async function loadSettings(webview: vscode.Webview) {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const cfg = vscode.workspace.getConfiguration("tars");
    const settings: Record<string, string> = {
      TARS_CLIENT_SERVER_URL: cfg.get<string>("serverUrl") || "",
      _apiKeyConfigured: resolveApiKey() ? "true" : "",
    };
    try {
      const res = await opts.nodeFetch(`${base}/api/settings`, { headers: opts.requestHeaders() });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(res);
      if (res.ok) {
        Object.assign(settings, await res.json() as Record<string, string>);
      } else {
        const body = await res.text().catch(() => "");
        settings._settingsError = `Backend settings unavailable: HTTP ${res.status}${body ? ` ${body.slice(0, 120)}` : ""}`;
      }
    } catch (err) {
      settings._settingsError = `Backend settings unavailable: ${opts.formatError(err)}`;
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;
    try {
      settings.TARS_CLIENT_QWEN_API_BASE = await opts.qwenCredentials.base();
      settings._qwenKeyConfigured = (await opts.qwenCredentials.configured()) ? "true" : "";
    } catch (error) {
      settings._settingsError = "Saved QwenCloud credentials could not be read. Remove and re-enter them.";
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;
    webview.postMessage({ type: "settingsData", settings });
  }

  async function saveSettings(webview: vscode.Webview, settings: Record<string, string>) {
    const previousBase = opts.serverUrl();
    const cfg = vscode.workspace.getConfiguration("tars");
    const updated: string[] = [];
    const clientServerUrl = (settings.TARS_CLIENT_SERVER_URL || "").trim();
    // The webview never receives the stored key: a blank field keeps it.
    const clientApiKey = (settings.TARS_CLIENT_API_KEY || "").trim();
    const clearApiKey = settings.TARS_CLIENT_CLEAR_API_KEY === "true";
    const apiKeyChanged = clearApiKey ? !!resolveApiKey() : !!clientApiKey && clientApiKey !== resolveApiKey();
    const qwenBase = (settings.TARS_CLIENT_QWEN_API_BASE || "").trim();
    const qwenKey = settings.TARS_CLIENT_QWEN_API_KEY || "";
    const clearQwenKey = settings.TARS_CLIENT_QWEN_CLEAR_KEY === "true";
    let savedQwenBase: string;
    try {
      savedQwenBase = clearQwenKey ? "" : await opts.qwenCredentials.base();
    } catch {
      webview.postMessage({ type: "settingsSaved", error: "Saved QwenCloud credentials could not be read. Remove and re-enter them." });
      return;
    }
    if (qwenBase && !clearQwenKey) {
      let host = "";
      try {
        const url = new URL(qwenBase);
        if (url.protocol === "https:" && !url.username && !url.password && !url.search &&
            !url.hash && (!url.port || url.port === "443")) host = url.hostname.toLowerCase();
      } catch { /* validated below */ }
      if (host !== "token-plan.maas.qwencloudapi.com" &&
          host !== "dashscope.aliyuncs.com" && !host.endsWith(".dashscope.aliyuncs.com")) {
        vscode.window.showWarningMessage("QwenCloud base URL must be an HTTPS QwenCloud or DashScope endpoint.");
        webview.postMessage({ type: "settingsSaved", error: "Invalid QwenCloud base URL." });
        return;
      }
    }
    const connectionChanged = (
      clientServerUrl !== (cfg.get<string>("serverUrl") || "")
      || apiKeyChanged
    );
    const qwenChanged = !!(qwenKey || clearQwenKey ||
      qwenBase !== savedQwenBase);
    if (connectionChanged && qwenChanged) {
      webview.postMessage({
        type: "settingsSaved",
        error: "Switch the TARS backend first, then save Qwen credentials for that account.",
      });
      return;
    }
    if (connectionChanged && !opts.canSwitchBackend()) {
      vscode.window.showWarningMessage("Finish the active turn before changing the backend connection.");
      webview.postMessage({ type: "settingsSaved", error: "Finish the active turn before changing the backend." });
      return;
    }
    delete settings.TARS_CLIENT_QWEN_API_BASE;
    delete settings.TARS_CLIENT_QWEN_API_KEY;
    delete settings.TARS_CLIENT_QWEN_CLEAR_KEY;
    if (clientServerUrl !== (cfg.get<string>("serverUrl") || "")) {
      await cfg.update("serverUrl", clientServerUrl, vscode.ConfigurationTarget.Global);
      updated.push("TARS_CLIENT_SERVER_URL");
    }
    if (apiKeyChanged) {
      try {
        await storeApiKey(clearApiKey ? "" : clientApiKey);
      } catch (err) {
        webview.postMessage({ type: "settingsSaved", error: `Could not save the TARS API key: ${opts.formatError(err)}` });
        return;
      }
      updated.push("TARS_CLIENT_API_KEY");
    }
    delete settings.TARS_CLIENT_SERVER_URL;
    delete settings.TARS_CLIENT_API_KEY;
    delete settings.TARS_CLIENT_CLEAR_API_KEY;
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const scopeChanged = base !== previousBase || updated.includes("TARS_CLIENT_API_KEY");
    if (scopeChanged) {
      await opts.resetSessionState();
    }
    if (qwenChanged) {
      if (qwenBase !== savedQwenBase) updated.push("TARS_CLIENT_QWEN_API_BASE");
      try {
        await opts.qwenCredentials.update(qwenBase, qwenKey, clearQwenKey);
      } catch {
        webview.postMessage({ type: "settingsSaved", error: "Could not save QwenCloud credentials in the IDE." });
        return;
      }
      if (qwenKey || clearQwenKey) updated.push("TARS_CLIENT_QWEN_API_KEY");
    }
    try {
      const res = await opts.nodeFetch(`${base}/api/settings`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...opts.requestHeaders() },
        body: JSON.stringify(settings),
      });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(res);
      if (res.ok) {
        const result = await res.json() as { ok: boolean; updated: string[] };
        updated.push(...(result.updated || []));
      }
    } catch (err) {
      opts.tarsDiagLine(`saveSettings: backend settings save skipped: ${opts.formatError(err)}`);
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;
    let qwenKeyConfigured: boolean;
    try {
      qwenKeyConfigured = await opts.qwenCredentials.configured();
    } catch {
      webview.postMessage({ type: "settingsSaved", error: "Saved QwenCloud credentials could not be read. Remove and re-enter them." });
      return;
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;
    webview.postMessage({
      type: "settingsSaved", updated, qwenKeyConfigured, qwenBase: clearQwenKey ? "" : qwenBase,
      apiKeyConfigured: !!resolveApiKey(),
    });
    await opts.initPanel(webview);
  }

  async function loadUserRules(webview: vscode.Webview) {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    const res = await opts.nodeFetch(`${base}/api/user_rules`, { headers: opts.requestHeaders() });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    opts.updateCookie(res);
    const data = await res.json() as { text: string };
    if (scope !== backendScopeId(opts.serverUrl())) return;
    webview.postMessage({ type: "userRulesData", text: data.text || "" });
  }

  /** Same path as `tars.project.user_rules.user_rules_path()` default — on the machine running this extension (your Mac). */
  async function mirrorUserRulesToLocalHome(text: string): Promise<void> {
    const dir = path.join(os.homedir(), ".tars");
    await fs.promises.mkdir(dir, { recursive: true });
    const body = (text || "").trim();
    const content = body + (body ? "\n" : "");
    await fs.promises.writeFile(path.join(dir, "user_rules.md"), content, "utf-8");
  }

  async function saveUserRules(webview: vscode.Webview, text: string) {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    try {
      const res = await opts.nodeFetch(`${base}/api/user_rules`, {
        method: "PUT",
        headers: { "Content-Type": "application/json", ...opts.requestHeaders() },
        body: JSON.stringify({ text }),
      });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(res);
      if (!res.ok) {
        webview.postMessage({ type: "userRulesSaved", ok: false });
        return;
      }
      const result = (await res.json()) as { ok: boolean };
      if (scope !== backendScopeId(opts.serverUrl())) return;
      const ok = Boolean(result.ok);
      if (ok) {
        try {
          await mirrorUserRulesToLocalHome(text);
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err);
          console.error("mirrorUserRulesToLocalHome:", err);
          vscode.window.showWarningMessage(
            `User rules saved on the TARS server but could not write ~/.tars/user_rules.md on this machine: ${msg}`,
          );
        }
      }
      webview.postMessage({ type: "userRulesSaved", ok });
    } catch (err) {
      if (scope !== backendScopeId(opts.serverUrl())) return;
      console.error("saveUserRules:", err);
      webview.postMessage({ type: "userRulesSaved", ok: false });
    }
  }

  return {
    loadSettings,
    saveSettings,
    loadUserRules,
    saveUserRules,
  };
}
