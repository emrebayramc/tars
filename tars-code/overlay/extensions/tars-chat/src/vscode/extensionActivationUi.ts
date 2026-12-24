import * as vscode from "vscode";

import { registerCopyContextTracking } from "./copyContextController";
import { createTarsChatViewProvider, TARS_CHAT_VIEW_TYPE } from "./chatViewProvider";
import { registerActivationUi } from "./activationUiController";
import { clearQueuedChatForBackend } from "../chatRetryQueue";
import { buildChatSurfaceHtmlForWebview } from "../chatSurfaceBody";
import type { TarsApp } from "../tars";
import { registerSlackMcp } from "./slackMcp";

export function registerExtensionActivationUi(context: vscode.ExtensionContext, options: TarsApp): void {
  registerSlackMcp(context);
  registerActivationUi(context, {
    getWorkspaceRoot: options.defaultRepositoryPath,
    trackRecentlyViewed: options.trackRecentlyViewed,
    resolveConflict: async (filePath: string) => {
      await options.getPanelController().openTarsPanel();
      const webview = options.activeChatWebview();
      if (!webview) {
        vscode.window.showWarningMessage("Open TARS Chat first (Cmd+L).");
        return;
      }
      const relativePath = vscode.workspace.asRelativePath(filePath);
      await options.handleChat(
        webview,
        `Resolve all git merge conflicts in \`${relativePath}\`. Read the file, understand both sides of each conflict, pick the correct resolution, and edit the file to remove all conflict markers.`,
      );
    },
    openPanel: async () => options.getPanelController().openTarsPanel(),
    promptForConnectionSetup: () => options.promptForConnectionSetup(true),
    initDashboardPanel: async () => {
      const webview = options.getDashboardWebview();
      if (webview) await options.getRuntimeController().initPanel(webview);
    },
    initChatPanel: async () => {
      const webview = options.getChatPanelWebview();
      if (webview) await options.getRuntimeController().initPanel(webview);
    },
    installAvailableTarsUpdate: options.installAvailableTarsUpdate,
    runManualUpdateCheck: options.runManualUpdateCheck,
    openRuntimeLog: options.openRuntimeLog,
    registerCopyContextTracking,
    onCopyContext: options.onCopyContext,
    viewType: TARS_CHAT_VIEW_TYPE,
    createViewProvider: () => createTarsChatViewProvider({
      extensionUri: context.extensionUri,
      buildDashboardHtml: page => buildChatSurfaceHtmlForWebview(page, "dashboard"),
      handleWebviewMessage: options.handleWebviewMessage,
      onDisposeWebview: (webview) => {
        clearQueuedChatForBackend(webview);
        options.stopWatchStream();
        options.disposeSurface(webview);
      },
      initPanel: (webview) => options.getRuntimeController().initPanel(webview),
      setDashboard: options.setDashboard,
    }),
  });
}
