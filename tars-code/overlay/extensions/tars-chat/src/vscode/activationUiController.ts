import * as vscode from "vscode";

import type { CopyContext } from "../webviewMessageTypes";
import { RETAIN_HIDDEN_DASHBOARD_CONTEXT } from "../webviewLifecyclePolicy";

interface RegisterActivationUiOptions {
  getWorkspaceRoot: () => string | undefined;
  trackRecentlyViewed: (path: string, workspaceRoot?: string) => void;
  resolveConflict: (filePath: string) => Promise<void>;
  openPanel: () => Promise<void>;
  promptForConnectionSetup: () => Promise<boolean>;
  initDashboardPanel: () => Promise<void>;
  initChatPanel: () => Promise<void>;
  installAvailableTarsUpdate: () => void;
  runManualUpdateCheck: () => Promise<void>;
  openRuntimeLog: () => void;
  registerCopyContextTracking: (context: vscode.ExtensionContext, onChange: (value: CopyContext) => void) => void;
  onCopyContext: (value: CopyContext) => void;
  viewType: string;
  createViewProvider: () => vscode.WebviewViewProvider;
}

export function registerActivationUi(context: vscode.ExtensionContext, opts: RegisterActivationUiOptions): void {
  const mergeConflictCodeLensProvider: vscode.CodeLensProvider = {
    provideCodeLenses(document: vscode.TextDocument): vscode.CodeLens[] {
      if (document.uri.scheme !== "file") return [];
      const lenses: vscode.CodeLens[] = [];
      for (let i = 0; i < document.lineCount; i++) {
        if (document.lineAt(i).text.startsWith("<<<<<<<")) {
          lenses.push(new vscode.CodeLens(new vscode.Range(i, 0, i, 0), {
            title: "$(sparkle) Resolve with TARS",
            tooltip: "Ask TARS to resolve this merge conflict",
            command: "tars.resolveConflict",
            arguments: [document.uri.fsPath],
          }));
        }
      }
      return lenses;
    },
  };

  context.subscriptions.push(
    vscode.languages.registerCodeLensProvider({ scheme: "file" }, mergeConflictCodeLensProvider),
  );

  const wsFolder = opts.getWorkspaceRoot();
  context.subscriptions.push(
    vscode.window.onDidChangeActiveTextEditor((editor) => {
      if (editor && editor.document.uri.scheme === "file") {
        opts.trackRecentlyViewed(editor.document.uri.fsPath, wsFolder);
      }
    }),
  );
  if (vscode.window.activeTextEditor?.document.uri.scheme === "file") {
    opts.trackRecentlyViewed(vscode.window.activeTextEditor.document.uri.fsPath, wsFolder);
  }

  context.subscriptions.push(
    vscode.commands.registerCommand("tars.openChat", () => opts.openPanel()),
  );
  context.subscriptions.push(
    vscode.commands.registerCommand("tars.setupConnection", async () => {
      const configured = await opts.promptForConnectionSetup();
      if (configured) {
        await opts.initDashboardPanel();
        await opts.initChatPanel();
      }
    }),
  );
  context.subscriptions.push(
    vscode.commands.registerCommand("tars.installUpdate", () => opts.installAvailableTarsUpdate()),
  );
  context.subscriptions.push(
    vscode.commands.registerCommand("tars.checkForUpdate", opts.runManualUpdateCheck),
  );
  context.subscriptions.push(
    vscode.commands.registerCommand("tars.openRuntimeLog", () => opts.openRuntimeLog()),
  );

  opts.registerCopyContextTracking(context, opts.onCopyContext);

  // Reuse the native list so webview sessions, files, dirty prompts, and editor
  // groups behave exactly like their editor tabs. Only set the initial layout;
  // subsequent user moves or visibility changes must remain untouched.
  if (!context.globalState.get<boolean>("tars.openEditorsLayoutInitialized")) {
    void (async () => {
      await vscode.commands.executeCommand("vscode.moveViews", {
        viewIds: ["workbench.explorer.openEditorsView"],
        destinationId: "workbench.view.extension.tars-sidebar",
      });
      await vscode.commands.executeCommand("workbench.files.action.focusOpenEditorsView", {
        preserveFocus: true,
      });
      await context.globalState.update("tars.openEditorsLayoutInitialized", true);
    })().catch((error: unknown) => {
      void vscode.window.showWarningMessage(`Could not initialize TARS Open Editors: ${String(error)}`);
    });
  }

  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider(
      opts.viewType,
      opts.createViewProvider(),
      { webviewOptions: { retainContextWhenHidden: RETAIN_HIDDEN_DASHBOARD_CONTEXT } },
    ),
  );

  // Chat opens in the editor; the activity-bar view remains a session/status dashboard.
  setTimeout(() => void opts.openPanel(), 1000);
}
