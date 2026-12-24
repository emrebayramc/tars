import { app, clipboard, shell as system } from "electron";
import { spawn } from "node:child_process";
import { EventEmitter } from "node:events";
import * as fs from "node:fs";
import * as path from "node:path";

import type { EditorHost, HostContext, HostLog } from "../../overlay/extensions/tars-chat/src/host";
import { createFiles } from "./files";
import { createMcp } from "./mcp";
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

function openSystemTerminal(folder: string): void {
  const [command, ...args] = process.platform === "darwin" ? ["/usr/bin/open", "-a", "Terminal", folder]
    : process.platform === "win32" ? ["cmd.exe", "/c", "start", "powershell.exe"]
      : ["x-terminal-emulator"];
  spawn(command, args, { cwd: folder, detached: true, stdio: "ignore" })
    .on("error", error => console.error(`Could not open a terminal: ${String(error)}`))
    .unref();
}

/** Runs TARS in its own window, without VS Code. */
export function createDesktopHost(shell: Shell, extensionPath: string): { host: EditorHost; context: HostContext; logsPath: string } {
  const data = app.getPath("userData");
  const logsPath = path.join(data, "logs");
  const settings = createSettings(path.join(data, "settings.json"), path.join(extensionPath, "package.json"));
  const globalState = createState(path.join(data, "state.json"));
  const folderChanges = new EventEmitter();
  const folders = () => (globalState.get<string[]>(FOLDERS_KEY) ?? []).filter(folder => fs.existsSync(folder));
  const ui = shell.createUi({
    createLog: name => createLog(logsPath, name),
    folderSelected: folder => {
      if (folders().includes(folder)) return;
      void globalState.update(FOLDERS_KEY, [...folders(), folder]);
      folderChanges.emit("change");
    },
  });
  const mcp = createMcp(message => { void ui.warn(message); });

  const host: EditorHost = {
    isLocalDesktop: true,
    ui,
    settings,
    workspace: {
      // Repositories the user added here. TARS may run tools in them.
      folders: () => folders().map(folder => ({ name: path.basename(folder), path: folder })),
      onDidChangeFolders: listener => listen(folderChanges, "change", listener),
      activeFolder: () => undefined,
      offerFolder: () => { },
      snapshot: () => ({ openFiles: [], diagnostics: [], terminals: [] }),
    },
    files: createFiles(settings, path.join(data, "scratch")),
    terminals: {
      openOutput: (name, output) => {
        const log = createLog(logsPath, `${name} commands`);
        output.opened(chunk => log.appendLine(chunk.trimEnd()));
      },
      toggleRepository: repository => openSystemTerminal(repository.path),
    },
    mcp,
    updates: { setAvailable: () => { }, install: async () => false },
    writeClipboard: async text => clipboard.writeText(text),
    openExternal: async url => {
      await system.openExternal(url);
      return true;
    },
  };
  return {
    host,
    logsPath,
    context: {
      appPath: extensionPath,
      storagePath: path.join(data, "storage"),
      globalState,
      workspaceState: createState(path.join(data, "workspace-state.json")),
      secrets: createSecrets(path.join(data, "secrets.json")),
      subscriptions: [mcp],
    },
  };
}
