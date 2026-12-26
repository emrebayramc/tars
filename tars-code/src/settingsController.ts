import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { host, type ChatSurface } from "./host";
import { isOtherServer, normalizeUrl, resolveApiKey, saveConnection, validateHttpUrl } from "./backendConfig";
import { backendScopeId } from "./backendSessionScope";
import { sanitizeHttpError } from "./chatRetryQueue";

export interface CreateSettingsControllerOptions {
  serverUrl: () => string;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  updateCookie: (res: Response, webview?: ChatSurface) => void;
  formatError: (err: unknown) => string;
  tarsDiagLine: (line: string) => void;
  initPanel: (webview: ChatSurface, background?: boolean) => Promise<void>;
  resetSessionState: () => Promise<void>;
  canSwitchBackend: () => boolean;
  qwenCredentials: {
    configured: () => Promise<boolean>;
    base: () => Promise<string>;
    update: (base: string, key: string, clear: boolean) => Promise<void>;
  };
}

export interface SettingsController {
  loadSettings(webview: ChatSurface): Promise<void>;
  saveSettings(webview: ChatSurface, settings: Record<string, string>): Promise<void>;
  loadUserRules(webview: ChatSurface): Promise<void>;
  saveUserRules(webview: ChatSurface, text: string): Promise<void>;
  loadAllowedFolders(webview: ChatSurface): Promise<void>;
  removeAllowedFolder(webview: ChatSurface, folder: string): Promise<void>;
}

export function createSettingsController(opts: CreateSettingsControllerOptions): SettingsController {
  /** The backend's settings that the page shows, to tell what the user changed. */
  let loaded: Record<string, string> = {};

  async function loadSettings(webview: ChatSurface) {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    let received: Record<string, string> = {};
    const settings: Record<string, string> = {
      TARS_CLIENT_SERVER_URL: host().settings.get<string>("serverUrl") || "",
      _apiKeyConfigured: resolveApiKey() ? "true" : "",
    };
    try {
      const res = await opts.nodeFetch(`${base}/api/settings`, { headers: opts.requestHeaders() });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(res);
      if (res.ok) {
        received = await res.json() as Record<string, string>;
        Object.assign(settings, received);
      } else {
        const body = await res.text().catch(() => "");
        settings._settingsError = `Backend settings unavailable: ${sanitizeHttpError(res.status, body).slice(0, 200)}`;
      }
    } catch (err) {
      settings._settingsError = `Backend settings unavailable: ${opts.formatError(err)}`;
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;
    try {
      settings.TARS_CLIENT_QWEN_API_BASE = await opts.qwenCredentials.base();
      settings._qwenKeyConfigured = (await opts.qwenCredentials.configured()) ? "true" : "";
    } catch (error) {
      // Something is saved, so the page offers to remove it.
      settings._qwenKeyConfigured = "true";
      settings._settingsError = "Saved QwenCloud credentials could not be read. Remove and re-enter them.";
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;
    loaded = received;
    webview.postMessage({ type: "settingsData", settings });
  }

  async function saveSettings(webview: ChatSurface, settings: Record<string, string>) {
    // Saving another address loads that server's settings, which must not count as what the page showed.
    const shown = loaded;
    const previousBase = opts.serverUrl();
    const savedServerUrl = host().settings.get<string>("serverUrl") || "";
    const updated: string[] = [];
    const clientServerUrl = normalizeUrl(settings.TARS_CLIENT_SERVER_URL || "");
    const addressProblem = clientServerUrl ? validateHttpUrl(clientServerUrl) : undefined;
    if (addressProblem) {
      webview.postMessage({ type: "settingsSaved", error: `The address is not valid. ${addressProblem}` });
      return;
    }
    if (shown.TARS_AGENTIC_MODEL && !settings.TARS_AGENTIC_MODEL?.trim()) {
      webview.postMessage({ type: "settingsSaved", error: "Enter a default model. TARS does not start without one." });
      return;
    }
    // The webview never receives the stored key: a blank field keeps it.
    const clientApiKey = (settings.TARS_CLIENT_API_KEY || "").trim();
    const clearApiKey = settings.TARS_CLIENT_CLEAR_API_KEY === "true";
    const apiKeyChanged = clearApiKey ? !!resolveApiKey() : !!clientApiKey && clientApiKey !== resolveApiKey();
    if (isOtherServer(clientServerUrl) && resolveApiKey() && !clientApiKey && !clearApiKey) {
      webview.postMessage({ type: "settingsSaved", error: "Enter the access key of the new server too, or remove the saved one. It belongs to the server you used before." });
      return;
    }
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
      let hostname = "";
      try {
        const url = new URL(qwenBase);
        if (url.protocol === "https:" && !url.username && !url.password && !url.search &&
            !url.hash && (!url.port || url.port === "443")) hostname = url.hostname.toLowerCase();
      } catch { /* validated below */ }
      if (hostname !== "token-plan.maas.qwencloudapi.com" &&
          hostname !== "dashscope.aliyuncs.com" && !hostname.endsWith(".dashscope.aliyuncs.com")) {
        host().ui.warn("QwenCloud base URL must be an HTTPS QwenCloud or DashScope endpoint.");
        webview.postMessage({ type: "settingsSaved", error: "Invalid QwenCloud base URL." });
        return;
      }
    }
    const connectionChanged = (
      clientServerUrl !== savedServerUrl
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
      host().ui.warn("Finish the active turn before changing the backend connection.");
      webview.postMessage({ type: "settingsSaved", error: "Finish the active turn before changing the backend." });
      return;
    }
    delete settings.TARS_CLIENT_QWEN_API_BASE;
    delete settings.TARS_CLIENT_QWEN_API_KEY;
    delete settings.TARS_CLIENT_QWEN_CLEAR_KEY;
    if (connectionChanged) {
      try {
        await saveConnection({
          url: clientServerUrl !== savedServerUrl ? clientServerUrl : undefined,
          key: !apiKeyChanged ? undefined : clearApiKey ? "" : clientApiKey,
        });
      } catch (err) {
        webview.postMessage({ type: "settingsSaved", error: `Could not save the connection: ${opts.formatError(err)}` });
        return;
      }
      if (clientServerUrl !== savedServerUrl) updated.push("TARS_CLIENT_SERVER_URL");
      if (apiKeyChanged) updated.push("TARS_CLIENT_API_KEY");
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
        webview.postMessage({ type: "settingsSaved", error: "Could not save QwenCloud credentials on this computer." });
        return;
      }
      if (qwenKey || clearQwenKey) updated.push("TARS_CLIENT_QWEN_API_KEY");
    }
    let backendProblem: string | undefined;
    // Only changes, so that switching servers does not copy the old server's settings to the new one.
    const changes = Object.fromEntries(Object.entries(settings).filter(([key, value]) => (value || "") !== (shown[key] || "")));
    if (Object.keys(changes).length) try {
      const res = await opts.nodeFetch(`${base}/api/settings`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...opts.requestHeaders() },
        body: JSON.stringify(changes),
      });
      if (scope !== backendScopeId(opts.serverUrl())) return;
      opts.updateCookie(res);
      if (res.ok) {
        const result = await res.json() as { ok: boolean; updated: string[] };
        updated.push(...(result.updated || []));
      } else {
        backendProblem = `TARS did not save the model settings: ${sanitizeHttpError(res.status, await res.text())}`;
      }
    } catch (err) {
      opts.tarsDiagLine(`saveSettings: backend settings save skipped: ${opts.formatError(err)}`);
      backendProblem = "TARS could not be reached, so the model settings were not saved.";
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
      type: "settingsSaved", error: backendProblem, updated, qwenKeyConfigured, qwenBase: clearQwenKey ? "" : qwenBase,
      apiKeyConfigured: !!resolveApiKey(),
    });
    await opts.initPanel(webview);
  }

  async function loadUserRules(webview: ChatSurface) {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    let res: Response;
    try {
      res = await opts.nodeFetch(`${base}/api/user_rules`, { headers: opts.requestHeaders() });
    } catch (err) {
      if (scope !== backendScopeId(opts.serverUrl())) return;
      webview.postMessage({ type: "userRulesData", error: `TARS could not load your rules: ${opts.formatError(err)}` });
      return;
    }
    if (scope !== backendScopeId(opts.serverUrl())) return;
    opts.updateCookie(res);
    if (!res.ok) {
      webview.postMessage({ type: "userRulesData", error: `TARS could not load your rules: HTTP ${res.status}` });
      return;
    }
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

  async function saveUserRules(webview: ChatSurface, text: string) {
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
          host().ui.warn(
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

  async function sendAllowedFolders(webview: ChatSurface, route: string, body?: object) {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    let message: { folders?: string[]; error?: string };
    try {
      const res = await opts.nodeFetch(`${base}${route}`, {
        method: body ? "POST" : "GET",
        headers: { "Content-Type": "application/json", ...opts.requestHeaders() },
        body: body && JSON.stringify(body),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      opts.updateCookie(res);
      message = await res.json() as { folders: string[] };
    } catch (err) {
      message = { error: `TARS could not ${body ? "remove the folder" : "load the allowed folders"}: ${opts.formatError(err)}` };
    }
    if (scope === backendScopeId(opts.serverUrl())) webview.postMessage({ type: "allowedFoldersData", ...message });
  }

  return {
    loadSettings,
    saveSettings,
    loadUserRules,
    saveUserRules,
    loadAllowedFolders: webview => sendAllowedFolders(webview, "/api/allowed_folders"),
    removeAllowedFolder: (webview, folder) => sendAllowedFolders(webview, "/api/allowed_folders/remove", { folder }),
  };
}
