import * as vscode from "vscode";

export interface CopyContext {
  text: string;
  filePath?: string;
  startLine?: number;
  endLine?: number;
  source: "editor" | "terminal";
  terminalName?: string;
  languageId?: string;
  timestamp: number;
}

export function registerCopyContextTracking(
  context: vscode.ExtensionContext,
  setLastCopyContext: (value: CopyContext) => void,
): void {
  function interceptEditorCopy(textEditor: vscode.TextEditor): void {
    const sel = textEditor.selection;
    const doc = textEditor.document;
    const selectedText = doc.getText(sel);
    if (selectedText) {
      setLastCopyContext({
        text: selectedText,
        filePath: doc.uri.fsPath,
        startLine: sel.start.line + 1,
        endLine: sel.end.line + 1,
        source: "editor",
        languageId: doc.languageId,
        timestamp: Date.now(),
      });
    }
    editorCopyDisposable.dispose();
    vscode.commands.executeCommand("editor.action.clipboardCopyAction").then(() => {
      editorCopyDisposable = vscode.commands.registerTextEditorCommand(
        "editor.action.clipboardCopyAction",
        interceptEditorCopy,
      );
    });
  }

  let editorCopyDisposable = vscode.commands.registerTextEditorCommand(
    "editor.action.clipboardCopyAction",
    interceptEditorCopy,
  );
  context.subscriptions.push(editorCopyDisposable);

  async function interceptTerminalCopy(): Promise<void> {
    termCopyDisposable.dispose();
    await vscode.commands.executeCommand("workbench.action.terminal.copySelection");
    const clipText = await vscode.env.clipboard.readText();
    if (clipText) {
      setLastCopyContext({
        text: clipText,
        source: "terminal",
        terminalName: vscode.window.activeTerminal?.name,
        timestamp: Date.now(),
      });
    }
    termCopyDisposable = vscode.commands.registerCommand(
      "workbench.action.terminal.copySelection",
      interceptTerminalCopy,
    );
  }

  let termCopyDisposable = vscode.commands.registerCommand(
    "workbench.action.terminal.copySelection",
    interceptTerminalCopy,
  );
  context.subscriptions.push(termCopyDisposable);
}
