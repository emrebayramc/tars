import { app, dialog, Menu, protocol, shell as system, type MenuItemConstructorOptions } from "electron";
import * as path from "node:path";

import { buildChatSurfaceHtml } from "../chatSurfaceBody";
import { setHost, type HostContext } from "../host";
import { startTars, stopTars } from "../tars";
import { connectFirstRun } from "./firstRun";
import { connectHome } from "./home";
import { createDesktopHost } from "./host";
import type { Panel } from "./panel";
import { createSettingsPage } from "./settings";
import { Shell } from "./shell";
import { skinFor } from "./skin";
import { connectTasks } from "./tasks";

/** The folder with package.json, media/ and pages/. */
const APP_PATH = path.join(__dirname, "..", "..");

/** Controls that live in the chat page but are reached from the session menu. */
const SESSION_MENU: ([label: string, elementId: string] | "separator")[] = [
  ["Rename…", "renameBtn"],
  ["Copy Session ID", "sessionIdCopyBtn"],
  "separator",
  ["Open File…", "repositoryOpenFileBtn"],
  ["Open Terminal", "repositoryTerminalBtn"],
  "separator",
  ["Inspect Model Requests", "llmRequestsBtn"],
  ["Session Logs", "logsBtn"],
  ["Export…", "exportBtn"],
  ["Import…", "importBtn"],
  "separator",
  ["Delete…", "deleteBtn"],
];

app.setName("TARS");
// Earlier, VS Code-based builds keep their data in "TARS".
app.setPath("userData", app.commandLine.getSwitchValue("user-data-dir") || path.join(app.getPath("appData"), "TARS Desktop"));
protocol.registerSchemesAsPrivileged([{ scheme: "tars", privileges: { standard: true, secure: true } }]);

function showSessionMenu(shell: Shell): void {
  const page = shell.activePage;
  if (page?.kind !== "chat") return;
  Menu.buildFromTemplate(SESSION_MENU.map(item => item === "separator"
    ? { type: "separator" }
    : { label: item[0], click: () => page.click(item[1]) })).popup();
}

function createMenu(shell: Shell, panel: Panel, actions: {
  run(action: string): Promise<void>; openSettings(): void; checkForUpdates(): void; openRuntimeLog(): void; openLogs(): void; setUp(): void;
}): Menu {
  /** On a Mac the menu outlives the window, so show the window first. */
  const inWindow = (click: () => unknown) => () => { void shell.open().then(click); };
  const settings: MenuItemConstructorOptions = {
    label: "Settings…", accelerator: "CmdOrCtrl+,",
    click: inWindow(actions.openSettings),
  };
  const template: MenuItemConstructorOptions[] = [
    {
      label: "File",
      submenu: [
        { label: "New Session", accelerator: "CmdOrCtrl+N", click: inWindow(() => actions.run("home")) },
        {
          label: "Close Session", accelerator: "CmdOrCtrl+W",
          click: () => { if (shell.isVisible && shell.activePage) shell.closePage(shell.activePage); },
        },
        ...process.platform === "darwin" ? [] : [settings, { role: "quit" } as const],
      ],
    },
    { role: "editMenu" },
    {
      label: "View",
      submenu: [
        { label: "Search Chats", accelerator: "CmdOrCtrl+K", click: inWindow(() => shell.searchChats()) },
        { label: "Toggle Sidebar", accelerator: "CmdOrCtrl+B", click: inWindow(() => shell.toggleSidebar()) },
        { label: "Toggle Side Panel", accelerator: "CmdOrCtrl+Alt+B", click: inWindow(() => panel.toggle()) },
        { type: "separator" },
        { label: "Changes", accelerator: "CmdOrCtrl+Shift+G", click: inWindow(() => panel.show("changes")) },
        { label: "Files", accelerator: "CmdOrCtrl+Shift+E", click: inWindow(() => panel.show("files")) },
        { label: "Terminal", accelerator: "Ctrl+`", click: inWindow(() => panel.toggle("terminal")) },
        { label: "Tasks", accelerator: "CmdOrCtrl+Shift+T", click: inWindow(() => panel.show("tasks")) },
        { type: "separator" },
        { label: "Focus Message Box", accelerator: "CmdOrCtrl+L", click: inWindow(() => shell.focusMessage()) },
        { type: "separator" },
        { role: "resetZoom" }, { role: "zoomIn" }, { role: "zoomOut" }, { role: "togglefullscreen" },
      ],
    },
    { role: "windowMenu" },
    {
      role: "help",
      submenu: [
        { label: "Set Up TARS…", click: inWindow(actions.setUp) },
        { label: "Runtime Log", click: inWindow(actions.openRuntimeLog) },
        { label: "Show Logs Folder", click: actions.openLogs },
        ...process.platform === "darwin" ? [] : [{ label: "Check for Updates…", click: inWindow(actions.checkForUpdates) }],
        { role: "toggleDevTools" },
      ],
    },
  ];
  if (process.platform === "darwin") {
    template.unshift({
      label: "TARS",
      submenu: [
        { role: "about" }, { label: "Check for Updates…", click: inWindow(actions.checkForUpdates) }, { type: "separator" }, settings, { type: "separator" },
        { role: "hide" }, { role: "hideOthers" }, { role: "unhide" }, { type: "separator" }, { role: "quit" },
      ],
    });
  }
  return Menu.buildFromTemplate(template);
}

async function start(): Promise<void> {
  const shell = new Shell(path.join(APP_PATH, "media"));
  shell.serve();
  const { host, context, logsPath, panel, mcp } = createDesktopHost(shell, APP_PATH);
  setHost(host);
  shell.sidebar.setHtml(page => buildChatSurfaceHtml(page, "dashboard", skinFor("dashboard")));
  await shell.open();

  const version = app.getVersion();
  const tars = await startTars(context, version, (page, surface) =>
    buildChatSurfaceHtml(page, surface, skinFor(surface)));
  tars.setDashboard(shell.sidebar);
  shell.folder = () => shell.recentChat
    ? tars.repositoryPathForSession(shell.recentChat.sessionId) ?? tars.recordedRepositoryPathForSession(shell.recentChat.sessionId)
    : shell.home.repository?.path;
  connectTasks(shell, tars.handleWebviewMessage);
  const home = connectHome(shell, tars, host.ui, context.globalState);
  shell.events.on("action", action => { if (action === "session-menu") showSessionMenu(shell); });
  const openLogs = () => { void system.openPath(logsPath); };
  const openSettings = createSettingsPage({ shell, tars, host, mcp, version, openLogs });
  const setUp = connectFirstRun({
    shell, tars, host, appPath: APP_PATH, dataFolder: path.join(context.storagePath, "backend"), useModel: home.useModel,
    addRepository: home.addRepository, connect: () => home.run("connection"),
  });
  shell.events.on("action", action => {
    if (action === "settings") openSettings();
    if (action === "setup") setUp();
  });
  Menu.setApplicationMenu(createMenu(shell, panel, {
    run: home.run,
    openRuntimeLog: () => { void tars.openRuntimeLog(); },
    openLogs,
    openSettings,
    setUp,
    checkForUpdates: () => { void tars.runManualUpdateCheck(); },
  }));

  app.on("before-quit", () => { shell.quitting = true; });
  app.on("activate", () => { void shell.open(); });
  app.on("second-instance", () => { void shell.open(); });
  app.on("will-quit", () => stop(context));
  await tars.getRuntimeController().initPanel(shell.sidebar);
}

function stop(context: HostContext): void {
  stopTars();
  for (const subscription of context.subscriptions) subscription.dispose();
}

if (app.requestSingleInstanceLock()) {
  app.on("window-all-closed", () => { if (process.platform !== "darwin") app.quit(); });
  app.whenReady().then(start).catch(error => {
    console.error(error);
    dialog.showErrorBox("TARS could not start", error instanceof Error ? error.message : String(error));
    app.exit(1);
  });
} else {
  app.quit();
}
