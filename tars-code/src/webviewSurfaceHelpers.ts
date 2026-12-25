import { host, type ChatPanel, type ChatSurface } from "./host";

export function allOpenWebviews(
  dashboardWebview: ChatSurface | undefined,
  editorChatPanels: Set<ChatPanel>,
): ChatSurface[] {
  const out: ChatSurface[] = [];
  if (dashboardWebview) out.push(dashboardWebview);
  for (const panel of editorChatPanels) out.push(panel.webview);
  return out;
}

export function activeChatWebview(
  chatPanelWebview: ChatSurface | undefined,
  dashboardWebview: ChatSurface | undefined,
): ChatSurface | undefined {
  return chatPanelWebview ?? dashboardWebview;
}

export function broadcastToWebviews(
  webviews: ChatSurface[],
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
  const folders = host().workspace.folders();
  tarsDiagLine(`workspace folder count: ${folders.length}`);
  for (const wf of folders) {
    const scoped = host().settings.get<string>("serverUrl");
    tarsDiagLine(`  folder "${wf.name}" (${wf.path}) tars.serverUrl=${scoped === undefined || scoped === "" ? "(inherit)" : scoped}`);
  }
  tarsDiagLine(`resolved serverUrl() used for fetch: ${serverUrl()}`);
}
