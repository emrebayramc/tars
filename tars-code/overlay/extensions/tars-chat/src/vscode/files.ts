import * as vscode from "vscode";

import type { HostFiles } from "../host";
import { replaceFilesContent } from "./editorFileEdits";
import { documentSymbols } from "./symbols";

export const files: HostFiles = {
  showText: async (filePath, { preview, lines }) => {
    const document = await vscode.workspace.openTextDocument(vscode.Uri.file(filePath));
    if (!lines) {
      await vscode.window.showTextDocument(document, { preview });
      return;
    }
    const lastLine = document.lineAt(Math.min(lines.end - 1, document.lineCount - 1));
    const selection = new vscode.Selection(
      new vscode.Position(lines.start - 1, 0),
      new vscode.Position(lines.end - 1, lastLine.text.length),
    );
    await vscode.window.showTextDocument(document, { preview, selection });
  },
  showUntitled: async (content, language) => {
    const document = await vscode.workspace.openTextDocument({ content, language });
    await vscode.window.showTextDocument(document, { preview: false });
  },
  open: (filePath, position) => {
    const options: vscode.TextDocumentShowOptions = { preview: true };
    if (position) {
      options.selection = new vscode.Range(
        position.line - 1, position.column - 1, position.line - 1, position.column - 1,
      );
    }
    return vscode.commands.executeCommand("vscode.open", vscode.Uri.file(filePath), options);
  },
  revealFolder: folderPath => vscode.commands.executeCommand("revealInExplorer", vscode.Uri.file(folderPath)),
  write: (filePath, content) => vscode.workspace.fs.writeFile(vscode.Uri.file(filePath), content),
  replaceContents: replaceFilesContent,
  symbols: documentSymbols,
};
