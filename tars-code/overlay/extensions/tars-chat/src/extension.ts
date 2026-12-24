import type * as vscode from "vscode";

import { setHost } from "./host";
import { startTars, stopTars } from "./tars";
import { registerExecutionStorage } from "./vscode/executionStorageUi";
import { registerExtensionActivationUi } from "./vscode/extensionActivationUi";
import { createVscodeHost } from "./vscode/host";

// Must match `TARS_BUILD` in `src/tars/__init__.py`.
// Update both together whenever you deploy a breaking server change.
const TARS_BUILD = "0.2.10";

export async function activate(context: vscode.ExtensionContext): Promise<void> {
  setHost(createVscodeHost(context));
  const tars = await startTars({
    appPath: context.extensionUri.fsPath,
    storagePath: context.globalStorageUri.fsPath,
    globalState: context.globalState,
    workspaceState: context.workspaceState,
    secrets: context.secrets,
    subscriptions: context.subscriptions,
  }, TARS_BUILD);
  registerExecutionStorage(context, tars.log);
  registerExtensionActivationUi(context, tars);
}

export function deactivate(): void {
  stopTars();
}
