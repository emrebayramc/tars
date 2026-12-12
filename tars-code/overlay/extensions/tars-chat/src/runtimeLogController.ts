import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

export interface RuntimeLogController {
  log: (message: string) => void;
  openRuntimeLog: () => Promise<void>;
}

export function createRuntimeLogController(
  context: vscode.ExtensionContext,
  outputChannel: vscode.OutputChannel,
): RuntimeLogController {
  let runtimeLogFilePath: string | undefined;
  runtimeLogFilePath = path.join(context.globalStorageUri.fsPath, "runtime.log");
  try {
    fs.mkdirSync(path.dirname(runtimeLogFilePath), { recursive: true });
  } catch {
    runtimeLogFilePath = undefined;
  }

  function appendRuntimeLogLine(line: string): void {
    if (!runtimeLogFilePath) {
      return;
    }
    try {
      fs.appendFileSync(runtimeLogFilePath, `${line}\n`, { encoding: "utf8" });
    } catch {
      // Keep chat runtime alive even if local log writes fail.
    }
  }

  function log(message: string): void {
    const line = `[${new Date().toISOString()}] ${message}`;
    outputChannel.appendLine(line);
    appendRuntimeLogLine(line);
  }

  async function openRuntimeLog(): Promise<void> {
    if (!runtimeLogFilePath) {
      void vscode.window.showWarningMessage("TARS runtime log is not initialized yet.");
      return;
    }
    try {
      const uri = vscode.Uri.file(runtimeLogFilePath);
      try {
        await vscode.workspace.fs.stat(uri);
      } catch {
        await vscode.workspace.fs.writeFile(uri, new TextEncoder().encode(""));
      }
      const document = await vscode.workspace.openTextDocument(uri);
      await vscode.window.showTextDocument(document, { preview: false });
    } catch (error) {
      void vscode.window.showErrorMessage(`Failed to open TARS runtime log: ${String(error)}`);
    }
  }

  log("TARS Chat extension activated");
  return {
    log,
    openRuntimeLog,
  };
}
