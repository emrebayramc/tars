import * as vscode from "vscode";

import {
  activeChatWebview as pickActiveChatWebview,
  allOpenWebviews as collectOpenWebviews,
  broadcastToWebviews as postToWebviews,
} from "./webviewSurfaceHelpers";

export function createExtensionWebviewSurfaces(options: {
  getDashboardWebview: () => vscode.Webview | undefined;
  editorChatPanels: Set<vscode.WebviewPanel>;
  getChatPanelWebview: () => vscode.Webview | undefined;
}) {
  const allOpenWebviews = (): vscode.Webview[] =>
    collectOpenWebviews(options.getDashboardWebview(), options.editorChatPanels);
  const activeChatWebview = (): vscode.Webview | undefined =>
    pickActiveChatWebview(options.getChatPanelWebview(), options.getDashboardWebview());
  const broadcastToWebviews = (message: Record<string, unknown>): void => {
    postToWebviews(allOpenWebviews(), message);
  };

  return { activeChatWebview, allOpenWebviews, broadcastToWebviews };
}
