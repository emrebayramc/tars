import * as vscode from "vscode";

import type { PageResources } from "../host";
import { mediaRoot, pageResources } from "./ui";
import { clearTarsUpdateView, setTarsUpdateView } from "./updateBadge";

export const TARS_CHAT_VIEW_TYPE = "tars.chatView";

interface CreateTarsChatViewProviderOptions {
  extensionUri: vscode.Uri;
  buildDashboardHtml: (page: PageResources) => string;
  handleWebviewMessage: (webview: vscode.Webview, msg: unknown) => Promise<void>;
  onDisposeWebview: (webview: vscode.Webview) => void;
  initPanel: (webview: vscode.Webview) => void | Promise<void>;
  setDashboard: (webview: vscode.Webview | undefined) => void;
}

export function createTarsChatViewProvider(opts: CreateTarsChatViewProviderOptions): vscode.WebviewViewProvider {
  return {
    resolveWebviewView(webviewView: vscode.WebviewView): void {
      opts.setDashboard(webviewView.webview);
      setTarsUpdateView(webviewView);

      webviewView.webview.options = {
        enableScripts: true,
        localResourceRoots: [mediaRoot(opts.extensionUri)],
      };
      webviewView.webview.html = opts.buildDashboardHtml(pageResources(webviewView.webview, opts.extensionUri));

      webviewView.webview.onDidReceiveMessage(async (msg) => {
        await opts.handleWebviewMessage(webviewView.webview, msg);
      });

      const disposingWebview = webviewView.webview;
      webviewView.onDidDispose(() => {
        opts.onDisposeWebview(disposingWebview);
        clearTarsUpdateView(webviewView);
        opts.setDashboard(undefined);
      });

      void opts.initPanel(webviewView.webview);
    },
  };
}
