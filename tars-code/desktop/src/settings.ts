import * as fs from "node:fs";
import * as path from "node:path";

import { isLocalUrl, serverUrl } from "../../overlay/extensions/tars-chat/src/backendConfig";
import type { EditorHost } from "../../overlay/extensions/tars-chat/src/host";
import type { TarsApp } from "../../overlay/extensions/tars-chat/src/tars";
import type { Mcp } from "./mcp";
import type { Page } from "./page";
import type { Shell } from "./shell";
import { PAGES } from "./skin";

/** Handled by TARS itself. The sidebar stands in for this page, because it follows every change of backend. */
const TARS_REQUESTS = new Set(["openSettings", "saveSettings", "loadUserRules", "saveUserRules"]);
const TARS_REPLIES = new Set(["settingsData", "settingsSaved", "userRulesData", "userRulesSaved"]);
/** Settings that belong to this computer. */
const APP_SETTINGS = [
  "editorCommand", "rootPath", "webSearch.provider", "webSearch.endpoint", "webSearch.apiKey", "oauthBrowserApp", "oauthChromeProfileDirectory",
];

interface Request {
  type?: string;
  name?: string;
  settings?: Record<string, string>;
}

/** The Settings page: backend, models, MCP servers, rules, and this app. */
export function createSettingsPage({ shell, tars, host, mcp, version, openLogs }: {
  shell: Shell; tars: TarsApp; host: EditorHost; mcp: Mcp; version: string; openLogs(): void;
}): () => void {
  let page: Page | undefined;
  const html = fs.readFileSync(path.join(PAGES, "settings.html"), "utf8");

  async function sendServers(): Promise<void> {
    const folder = shell.folder();
    void page?.postMessage({
      type: "mcpServers", servers: await mcp.list(folder), repository: folder && path.basename(folder), localBackend: isLocalUrl(serverUrl()),
    });
  }

  const sendApp = () => page?.postMessage({
    type: "appSettings", version, settings: Object.fromEntries(APP_SETTINGS.map(name => [name, host.settings.get<string>(name) ?? ""])),
  });

  async function changeServer(change: () => Promise<void>): Promise<void> {
    let problem: string | undefined;
    try {
      await change();
    } catch (error) {
      problem = error instanceof Error ? error.message : String(error);
    }
    await sendServers();
    if (problem) void page?.postMessage({ type: "mcpProblem", text: problem });
  }

  const requests: Record<string, (request: Request) => unknown> = {
    "app.load": sendApp,
    "app.save": async ({ settings = {} }) => {
      for (const name of APP_SETTINGS) if (name in settings) await host.settings.setUser(name, settings[name].trim() || undefined);
      void page?.postMessage({ type: "appSaved" });
    },
    "app.update": tars.runManualUpdateCheck,
    "app.log": tars.openRuntimeLog,
    "app.logs": openLogs,
    "mcp.load": sendServers,
    "mcp.connect": ({ name = "" }) => changeServer(() => mcp.connect(name, shell.folder())),
    "mcp.signOut": ({ name = "" }) => changeServer(() => mcp.signOut(name, shell.folder())),
    "mcp.cancel": mcp.cancelSignIn,
  };

  shell.sidebar.onPost(message => {
    if (TARS_REPLIES.has((message as Request).type ?? "")) void page?.postMessage(message);
  });

  return () => {
    if (page) {
      shell.show(page);
      return;
    }
    page = shell.addPage("other", "Settings");
    page.setHtml(() => html);
    page.onDidDispose(() => { page = undefined; });
    page.onDidReceiveMessage(message => {
      const request = message as Request;
      const answered = TARS_REQUESTS.has(request.type ?? "")
        ? tars.handleWebviewMessage(shell.sidebar, request)
        : Promise.resolve(requests[request.type ?? ""]?.(request));
      answered.catch(error => { void host.ui.error(String(error)); });
    });
    shell.show(page);
  };
}
