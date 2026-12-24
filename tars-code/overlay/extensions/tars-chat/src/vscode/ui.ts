import * as vscode from "vscode";

import type { ChatPanel, ChatPanelOptions, HostUi, PageResources, PickItem } from "../host";

export function mediaRoot(extensionUri: vscode.Uri): vscode.Uri {
  return vscode.Uri.joinPath(extensionUri, "media");
}

export function pageResources(webview: vscode.Webview, extensionUri: vscode.Uri): PageResources {
  return {
    cspSource: webview.cspSource,
    mediaUri: name => String(webview.asWebviewUri(vscode.Uri.joinPath(mediaRoot(extensionUri), name))),
  };
}

function createPanel(extensionUri: vscode.Uri, options: ChatPanelOptions): ChatPanel {
  const panel = vscode.window.createWebviewPanel(
    options.viewType,
    options.title,
    {
      viewColumn: options.beside ? vscode.ViewColumn.Beside : vscode.ViewColumn.Active,
      preserveFocus: options.preserveFocus === true,
    },
    {
      enableScripts: true,
      retainContextWhenHidden: options.retainWhenHidden,
      localResourceRoots: options.loadsMedia ? [mediaRoot(extensionUri)] : [],
    },
  );
  return {
    webview: panel.webview,
    get title() { return panel.title; },
    set title(value: string) { panel.title = value; },
    setHtml: build => { panel.webview.html = build(pageResources(panel.webview, extensionUri)); },
    reveal: () => {
      if (options.beside) panel.reveal(vscode.ViewColumn.Beside);
      else panel.reveal(panel.viewColumn, false);
    },
    onDidReceiveMessage: listener => panel.webview.onDidReceiveMessage(listener),
    onDidActivate: listener => panel.onDidChangeViewState(event => {
      if (event.webviewPanel.active) listener();
    }),
    onDidDispose: listener => panel.onDidDispose(listener),
  };
}

async function pick<T extends PickItem>(
  items: readonly T[],
  options: { title: string; placeHolder?: string; matchOnDescription?: boolean; ignoreFocusOut?: boolean },
  signal?: AbortSignal,
): Promise<T | undefined> {
  if (!signal) return vscode.window.showQuickPick(items, options);
  const cancellation = new vscode.CancellationTokenSource();
  const cancel = () => cancellation.cancel();
  signal.addEventListener("abort", cancel, { once: true });
  if (signal.aborted) cancel();
  try {
    return await vscode.window.showQuickPick(items, options, cancellation.token);
  } finally {
    signal.removeEventListener("abort", cancel);
    cancellation.dispose();
  }
}

export function createUi(extensionUri: vscode.Uri): HostUi {
  return {
    info: (message, ...actions) => vscode.window.showInformationMessage(message, ...actions),
    warn: (message, ...actions) => vscode.window.showWarningMessage(message, ...actions),
    error: (message, ...actions) => vscode.window.showErrorMessage(message, ...actions),
    modal: (level, message, detail, ...actions) => {
      const options: vscode.MessageOptions = { modal: true, detail };
      return level === "info"
        ? vscode.window.showInformationMessage(message, options, ...actions)
        : vscode.window.showWarningMessage(message, options, ...actions);
    },
    input: options => vscode.window.showInputBox({ ...options, ignoreFocusOut: true }),
    pick,
    selectFolder: async openLabel => {
      const picked = await vscode.window.showOpenDialog({
        canSelectFiles: false, canSelectFolders: true, canSelectMany: false, openLabel,
      });
      return picked?.[0]?.fsPath;
    },
    selectFile: async options => {
      const picked = await vscode.window.showOpenDialog({ ...options, canSelectMany: false });
      return picked?.[0]?.fsPath;
    },
    saveFile: async ({ defaultPath, ...options }) => {
      const destination = await vscode.window.showSaveDialog({
        ...options, defaultUri: vscode.Uri.file(defaultPath),
      });
      return destination?.fsPath;
    },
    createPanel: options => createPanel(extensionUri, options),
    createLog: name => {
      const channel = vscode.window.createOutputChannel(name);
      return {
        appendLine: line => channel.appendLine(line),
        show: () => channel.show(true),
        dispose: () => channel.dispose(),
      };
    },
  };
}
