import * as vscode from "vscode";

export function allOpenWebviews(
  dashboardWebview: vscode.Webview | undefined,
  editorChatPanels: Set<vscode.WebviewPanel>,
): vscode.Webview[] {
  const out: vscode.Webview[] = [];
  if (dashboardWebview) out.push(dashboardWebview);
  for (const panel of editorChatPanels) out.push(panel.webview);
  return out;
}

export function activeChatWebview(
  chatPanelWebview: vscode.Webview | undefined,
  dashboardWebview: vscode.Webview | undefined,
): vscode.Webview | undefined {
  return chatPanelWebview ?? dashboardWebview;
}

export function broadcastToWebviews(
  webviews: vscode.Webview[],
  message: Record<string, unknown>,
): void {
  for (const webview of webviews) {
    try {
      webview.postMessage(message);
    } catch {
      // webview disposed
    }
  }
}

export function logConnectionConfig(
  tarsDiagLine: (message: string) => void,
  serverUrl: () => string,
): void {
  const folders = vscode.workspace.workspaceFolders ?? [];
  tarsDiagLine(`workspace folder count: ${folders.length}`);
  for (const wf of folders) {
    const scoped = vscode.workspace.getConfiguration("tars", wf.uri).get<string | undefined>("serverUrl");
    tarsDiagLine(`  folder "${wf.name}" (${wf.uri.fsPath}) tars.serverUrl=${scoped === undefined || scoped === "" ? "(inherit)" : scoped}`);
  }
  tarsDiagLine(`resolved serverUrl() used for fetch: ${serverUrl()}`);
}
