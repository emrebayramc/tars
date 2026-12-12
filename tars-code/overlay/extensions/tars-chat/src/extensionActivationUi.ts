import * as vscode from "vscode";

import { registerCopyContextTracking } from "./copyContextController";
import { createTarsChatViewProvider, TARS_CHAT_VIEW_TYPE } from "./chatViewProvider";
import { registerActivationUi } from "./activationUiController";
import { clearQueuedChatForBackend } from "./chatRetryQueue";
import { buildChatSurfaceHtmlForWebview } from "./chatSurfaceBody";
import type { PanelController } from "./panelController";
import type { RuntimeController } from "./runtimeController";
import { registerSlackMcp } from "./slackMcp";

export function registerExtensionActivationUi(options: {
  context: vscode.ExtensionContext;
  extensionUri: vscode.Uri;
  defaultRepositoryPath: () => string | undefined;
  trackRecentlyViewed: (path: string, workspaceRoot?: string) => void;
  getPanelController: () => PanelController;
  getRuntimeController: () => RuntimeController;
  activeChatWebview: () => vscode.Webview | undefined;
  getDashboardWebview: () => vscode.Webview | undefined;
  getChatPanelWebview: () => vscode.Webview | undefined;
  handleChat: (webview: vscode.Webview, text: string) => Promise<void>;
  promptForConnectionSetup: (force?: boolean) => Promise<boolean>;
  installAvailableTarsUpdate: () => void;
  runManualUpdateCheck: () => Promise<void>;
  openRuntimeLog: () => Promise<void>;
  onCopyContext: (value: unknown) => void;
  handleWebviewMessage: (webview: vscode.Webview, msg: unknown) => Promise<void>;
  stopWatchStream: () => void;
  disposeSurface: (webview: vscode.Webview) => void;
  setView: (view: vscode.WebviewView | undefined) => void;
}): void {
  registerSlackMcp(options.context);
  registerActivationUi(options.context, {
    extensionUri: options.extensionUri,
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
      extensionUri: options.extensionUri,
      buildDashboardHtml: (webview) => buildChatSurfaceHtmlForWebview(webview, options.extensionUri, "dashboard"),
      handleWebviewMessage: options.handleWebviewMessage,
      onDisposeWebview: (webview) => {
        clearQueuedChatForBackend(webview);
        options.stopWatchStream();
        options.disposeSurface(webview);
      },
      initPanel: (webview) => options.getRuntimeController().initPanel(webview),
      setView: options.setView,
    }),
  });
}
