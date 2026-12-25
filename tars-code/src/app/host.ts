import { app, clipboard, shell as system } from "electron";
import { EventEmitter } from "node:events";
import * as fs from "node:fs";
import * as path from "node:path";

import type { EditorHost, HostContext, HostLog, HostSettings } from "../host";
import { createFiles, launch, openInEditor } from "./files";
import { createMcp, type Mcp } from "./mcp";
import { createPanel, type Panel } from "./panel";
import type { Shell } from "./shell";
import { createSecrets, createSettings, createState, listen } from "./store";

const FOLDERS_KEY = "desktop.folders";

function createLog(folder: string, name: string): HostLog {
  fs.mkdirSync(folder, { recursive: true });
  const stream = fs.createWriteStream(path.join(folder, `${name}.log`));
  stream.on("error", error => console.error(`Could not write the ${name} log: ${String(error)}`));
  return {
    appendLine: line => { stream.write(`${line}\n`); },
    // Logs open from the Help menu.
    show: () => { },
    dispose: () => { stream.end(); },
  };
}

/** Sign-in pages can open in a chosen browser or Chrome profile, for people with separate work accounts. */
async function openSignInPage(settings: HostSettings, url: string): Promise<boolean> {
  const browser = settings.get<string>("oauthBrowserApp");
  const profile = settings.get<string>("oauthChromeProfileDirectory");
  if (!browser && !profile) {
    await system.openExternal(url);
    return true;
  }
  const args = [...profile ? [`--profile-directory=${profile}`] : [], url];
  if (process.platform === "darwin") await launch("/usr/bin/open", ["-na", browser || "Google Chrome", "--args", ...args]);
  else await launch(browser || (process.platform === "win32" ? "chrome.exe" : "google-chrome"), args);
  return true;
}

/** Gives TARS its window, files, terminals and settings. */
export function createDesktopHost(shell: Shell, appPath: string): {
  host: EditorHost; context: HostContext; logsPath: string; panel: Panel; mcp: Mcp;
} {
  const data = app.getPath("userData");
  const logsPath = path.join(data, "logs");
  const settings = createSettings(path.join(data, "settings.json"));
  const globalState = createState(path.join(data, "state.json"));
  const folderChanges = new EventEmitter();
  const folders = () => (globalState.get<string[]>(FOLDERS_KEY) ?? []).filter(folder => fs.existsSync(folder));
  const ui = shell.createUi({
    createLog: name => createLog(logsPath, name),
    folderSelected: folder => {
      // Keeps folders on a drive that is not connected now.
      const saved = globalState.get<string[]>(FOLDERS_KEY) ?? [];
      if (saved.includes(folder)) return;
      void globalState.update(FOLDERS_KEY, [...saved, folder]);
      folderChanges.emit("change");
    },
  });
  const panel = createPanel(shell, (filePath, line) => openInEditor(settings, filePath, line));
  const secrets = createSecrets(path.join(data, "secrets.json"));
  const mcp = createMcp({ secrets, ui, openExternal: url => openSignInPage(settings, url) }, globalState, {
    warn: message => { void ui.warn(message); },
    offerSignIn: async message => await ui.info(message, "Sign in") === "Sign in",
    allowServers: async (root, servers) => {
      const answer = await ui.modal(
        "warn", `Let ${path.basename(root)} use its MCP servers?`,
        `They run with your access, so allow them only if you trust this repository.\n\n${servers.join("\n\n")}`, "Allow",
      );
      return shell.isOpen ? answer === "Allow" : undefined;
    },
  });

  const host: EditorHost = {
    ui,
    settings,
    workspace: {
      // Repositories the user added here. TARS may run tools in them.
      folders: () => folders().map(folder => ({ name: path.basename(folder), path: folder })),
      onDidChangeFolders: listener => listen(folderChanges, "change", listener),
    },
    files: createFiles(settings, path.join(data, "scratch"), panel.view),
    terminals: {
      openOutput: panel.terminals.openOutput,
      toggleRepository: () => panel.toggle("terminal"),
    },
    mcp,
    writeClipboard: async text => clipboard.writeText(text),
    openExternal: async url => {
      await system.openExternal(url);
      return true;
    },
  };
  return {
    host,
    logsPath,
    panel,
    mcp,
    context: {
      appPath,
      storagePath: path.join(data, "storage"),
      globalState,
      workspaceState: createState(path.join(data, "workspace-state.json")),
      secrets,
      subscriptions: [mcp, panel.terminals],
    },
  };
}
