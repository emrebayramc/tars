import * as fs from "node:fs";
import * as path from "node:path";

import { describeError, resolveApiKey } from "../backendConfig";
import type { EditorHost } from "../host";
import type { TarsApp } from "../tars";
import { UNREACHABLE, type Mcp } from "./mcp";
import type { Page } from "./page";
import type { Shell } from "./shell";
import { PAGES } from "./skin";

/** Handled by TARS itself. The sidebar stands in for this page, because it follows every change of backend. */
const TARS_REQUESTS = new Set(["openSettings", "saveSettings", "loadUserRules", "saveUserRules", "loadAllowedFolders", "removeAllowedFolder"]);
const TARS_REPLIES = new Set(["settingsData", "settingsSaved", "userRulesData", "userRulesSaved", "allowedFoldersData"]);
/** Settings that belong to this computer. */
const APP_SETTINGS = [
  "editorCommand", "rootPath", "webSearch.provider", "webSearch.endpoint", "webSearch.apiKey", "oauthBrowserApp", "oauthChromeProfileDirectory",
];

interface Request {
  type?: string;
  name?: string;
  /** The server configuration a button was shown for. */
  id?: string;
  settings?: Record<string, string>;
}

/** The Settings page: backend, models, MCP servers, rules, and this app. */
export function createSettingsPage({ shell, tars, host, mcp, version, openLogs }: {
  shell: Shell; tars: TarsApp; host: EditorHost; mcp: Mcp; version: string; openLogs(): void;
}): () => void {
  let page: Page | undefined;
  /** The folder whose servers the page was last sent. */
  let listed: string | undefined;
  const html = fs.readFileSync(path.join(PAGES, "settings.html"), "utf8");

  async function sendServers(): Promise<void> {
    const folder = listed = shell.folder();
    void page?.postMessage({
      type: "mcpServers", servers: await mcp.list(folder), repository: folder && path.basename(folder), usable: tars.runsBackend() || !!resolveApiKey(),
    });
  }

  const sendApp = () => page?.postMessage({
    type: "appSettings", version, settings: Object.fromEntries(APP_SETTINGS.map(name => [name, host.settings.get<string>(name) ?? ""])),
  });

  async function changeServer(name: string, change: () => Promise<void>): Promise<void> {
    let problem: string | undefined;
    try {
      await change();
    } catch (error) {
      problem = `${name}: ${describeError(error, UNREACHABLE)}`;
    }
    await sendServers();
    if (problem) void page?.postMessage({ type: "mcpProblem", text: problem });
  }

  const requests: Record<string, (request: Request) => unknown> = {
    "app.load": sendApp,
    "app.save": async ({ settings = {} }) => {
      for (const name of APP_SETTINGS) if (name in settings) await host.settings.setUser(name, settings[name].trim() || undefined);
      void page?.postMessage({ type: "appSaved" });
      void sendApp();
    },
    "app.update": tars.runManualUpdateCheck,
    "app.log": tars.openRuntimeLog,
    "app.logs": openLogs,
    "mcp.load": sendServers,
    "mcp.connect": ({ name = "", id }) => changeServer(name, () => mcp.connect(name, id, shell.folder())),
    "mcp.signOut": ({ name = "", id }) => changeServer(name, () => mcp.signOut(name, id, shell.folder())),
    "mcp.cancel": mcp.cancelSignIn,
  };

  let backend: string | undefined;
  shell.sidebar.onPost(message => {
    const { type = "", backendScope, online } = message as Request & { backendScope?: string; online?: boolean };
    if (type === "backendStatus" && online) void page?.postMessage({ type: "backendOnline" });
    if (TARS_REPLIES.has(type)) void page?.postMessage(message);
    if (type !== "backendContext" || backendScope === backend) return;
    // The page still shows the settings and rules of the server before.
    if (backend) void page?.postMessage({ type: "backendChanged" });
    backend = backendScope;
  });
  // The repository may have changed while the page was in the background, or when the chat below it loads.
  const refreshServers = () => {
    if (page && shell.activePage === page) sendServers().catch(error => { void host.ui.error(describeError(error)); });
  };
  shell.events.on("shown", refreshServers);
  // A chat may have allowed a folder while the page was in the background.
  shell.events.on("shown", () => {
    if (page && shell.activePage === page) void tars.handleWebviewMessage(shell.sidebar, { type: "loadAllowedFolders" });
  });
  shell.events.on("chat-post", (chat: Page, { type }: { type?: string }) => {
    if (type === "loadSession" && chat === shell.recentChat && shell.folder() !== listed) refreshServers();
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
      answered.catch(error => { void host.ui.error(describeError(error)); });
    });
    shell.show(page);
  };
}
