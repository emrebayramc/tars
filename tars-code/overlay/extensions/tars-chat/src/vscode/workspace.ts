import * as vscode from "vscode";

import type { EditorSnapshot, HostWorkspace } from "../host";
import { offerRepositoryWorkspaceFolder } from "./repositoryWorkspaceFolders";

function activeFile(): EditorSnapshot["activeFile"] {
  const editor = vscode.window.activeTextEditor;
  if (!editor || editor.document.uri.scheme !== "file") return undefined;
  const { document, selection } = editor;
  const visible = editor.visibleRanges[0];
  return {
    path: document.uri.fsPath,
    languageId: document.languageId,
    lineCount: document.lineCount,
    visibleLines: visible ? { start: visible.start.line + 1, end: visible.end.line + 1 } : undefined,
    cursorLine: selection.active.line + 1,
    selection: selection.isEmpty ? undefined : {
      startLine: selection.start.line + 1,
      endLine: selection.end.line + 1,
      text: document.getText(selection),
    },
  };
}

function openFiles(): string[] {
  const paths: string[] = [];
  for (const group of vscode.window.tabGroups.all) {
    for (const tab of group.tabs) {
      const input = tab.input;
      if (input && typeof input === "object" && "uri" in input) {
        const uri = (input as { uri: vscode.Uri }).uri;
        if (uri.scheme === "file") paths.push(uri.fsPath);
      }
    }
  }
  return paths;
}

function problems(): EditorSnapshot["diagnostics"] {
  const found: EditorSnapshot["diagnostics"] = [];
  for (const [uri, diagnostics] of vscode.languages.getDiagnostics()) {
    if (uri.scheme !== "file") continue;
    for (const item of diagnostics) {
      if (item.severity > vscode.DiagnosticSeverity.Warning) continue;
      found.push({
        path: uri.fsPath,
        severity: item.severity === vscode.DiagnosticSeverity.Error ? "error" : "warning",
        message: item.message,
        line: item.range.start.line + 1,
      });
    }
  }
  return found;
}

export const workspace: HostWorkspace = {
  folders: () => (vscode.workspace.workspaceFolders ?? []).map(({ name, uri }) => ({ name, path: uri.fsPath })),
  onDidChangeFolders: listener => vscode.workspace.onDidChangeWorkspaceFolders(() => listener()),
  activeFolder: () => {
    const uri = vscode.window.activeTextEditor?.document.uri;
    return uri?.scheme === "file" ? vscode.workspace.getWorkspaceFolder(uri)?.uri.fsPath : undefined;
  },
  offerFolder: repositoryPath => { void offerRepositoryWorkspaceFolder(repositoryPath); },
  snapshot: () => ({
    activeFile: activeFile(),
    openFiles: openFiles(),
    diagnostics: problems(),
    terminals: vscode.window.terminals.map(terminal => ({
      name: terminal.name,
      active: terminal === vscode.window.activeTerminal,
    })),
  }),
};
