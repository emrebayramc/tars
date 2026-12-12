import * as vscode from "vscode";

import { clearTarsUpdateView, setTarsUpdateView } from "./updateIndicator";

export const TARS_CHAT_VIEW_TYPE = "tars.chatView";

interface CreateTarsChatViewProviderOptions {
  extensionUri: vscode.Uri;
  buildDashboardHtml: (webview: vscode.Webview) => string;
  handleWebviewMessage: (webview: vscode.Webview, msg: unknown) => Promise<void>;
  onDisposeWebview: (webview: vscode.Webview) => void;
  initPanel: (webview: vscode.Webview) => void | Promise<void>;
  setView: (view: vscode.WebviewView | undefined) => void;
}

export function createTarsChatViewProvider(opts: CreateTarsChatViewProviderOptions): vscode.WebviewViewProvider {
  return {
    resolveWebviewView(webviewView: vscode.WebviewView): void {
      opts.setView(webviewView);
      setTarsUpdateView(webviewView);

      webviewView.webview.options = {
        enableScripts: true,
        localResourceRoots: [vscode.Uri.joinPath(opts.extensionUri, "media")],
      };
      webviewView.webview.html = opts.buildDashboardHtml(webviewView.webview);

      webviewView.webview.onDidReceiveMessage(async (msg) => {
        await opts.handleWebviewMessage(webviewView.webview, msg);
      });

      const disposingWebview = webviewView.webview;
      webviewView.onDidDispose(() => {
        opts.onDisposeWebview(disposingWebview);
        clearTarsUpdateView(webviewView);
        opts.setView(undefined);
      });

      void opts.initPanel(webviewView.webview);
    },
  };
}
