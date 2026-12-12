import * as path from "path";
import * as vscode from "vscode";

import { resolvePath } from "./fileTools";
import { listRepositoryFiles } from "./repositoryFileLister";
import { offerRepositoryWorkspaceFolder } from "./repositoryWorkspaceFolders";
import type { WebviewMessageControllerOptions } from "./webviewMessageTypes";
import { handleChatResourceMessage } from "./webviewChatResources";

export function repositoryPathForWebview(
  opts: WebviewMessageControllerOptions,
  webview: vscode.Webview,
): string | undefined {
  return opts.repositoryPathForSession(opts.surfaceState(webview).currentSessionId);
}

function resolveRepositoryPath(repositoryRoot: string, inputPath: string): string | undefined {
  try {
    return resolvePath(inputPath, repositoryRoot);
  } catch {
    return undefined;
  }
}

export async function openRepositoryFile(
  opts: WebviewMessageControllerOptions,
  sessionId: string,
): Promise<void> {
  const repositoryRoot = opts.repositoryPathForSession(sessionId);
  if (!repositoryRoot) {
    vscode.window.showWarningMessage("tars-chat: no repository is associated with this session.");
    return;
  }
  const files = await listRepositoryFiles(repositoryRoot);
  if (files.length === 0) {
    vscode.window.showWarningMessage("tars-chat: no files found in this repository.");
    return;
  }
  const repoName = path.basename(repositoryRoot) || repositoryRoot;
  const pick = await vscode.window.showQuickPick(
    files.map((rel) => ({ label: rel, description: repoName })),
    {
      title: `Open file in ${repoName}`,
      placeHolder: "Type to filter files",
      matchOnDescription: true,
    },
  );
  if (!pick) {
    return;
  }
  const fullPath = resolveRepositoryPath(repositoryRoot, pick.label);
  if (!fullPath) {
    vscode.window.showWarningMessage("tars-chat: file action is outside the selected repository.");
    return;
  }
  const uri = vscode.Uri.file(fullPath);
  const doc = await vscode.workspace.openTextDocument(uri);
  await vscode.window.showTextDocument(doc, { preview: true });
  void offerRepositoryWorkspaceFolder(repositoryRoot);
}

export async function applyCode(
  opts: WebviewMessageControllerOptions,
  webview: vscode.Webview,
  typed: Record<string, unknown>,
): Promise<void> {
  const filePath = typed.filePath as string;
  const code = typed.code as string;
  const workspaceRoot = repositoryPathForWebview(opts, webview);
  const fullPath = workspaceRoot ? resolveRepositoryPath(workspaceRoot, filePath) : undefined;
  if (!fullPath) {
    vscode.window.showWarningMessage("tars-chat: file action is outside the selected repository.");
    return;
  }
  const uri = vscode.Uri.file(fullPath);
  const encoder = new TextEncoder();
  await vscode.workspace.fs.writeFile(uri, encoder.encode(code));
  const doc = await vscode.workspace.openTextDocument(uri);
  await vscode.window.showTextDocument(doc, { preview: false });
}

export async function openFileAtLine(
  opts: WebviewMessageControllerOptions,
  webview: vscode.Webview,
  typed: Record<string, unknown>,
): Promise<void> {
  const filePath = String(typed.filePath || "");
  const startLine = Math.max(1, parseInt(String(typed.startLine || "1"), 10));
  const endLine = Math.max(startLine, parseInt(String(typed.endLine || String(startLine)), 10));
  if (!filePath) {
    return;
  }

  const workspaceRoot = repositoryPathForWebview(opts, webview);
  const fullPath = workspaceRoot ? resolveRepositoryPath(workspaceRoot, filePath) : undefined;
  if (!fullPath) {
    vscode.window.showWarningMessage("tars-chat: file action is outside the selected repository.");
    return;
  }
  const uri = vscode.Uri.file(fullPath);
  try {
    const doc = await vscode.workspace.openTextDocument(uri);
    const startPos = new vscode.Position(startLine - 1, 0);
    const endPos = new vscode.Position(
      endLine - 1,
      doc.lineAt(Math.min(endLine - 1, doc.lineCount - 1)).text.length,
    );
    const selection = new vscode.Selection(startPos, endPos);
    await vscode.window.showTextDocument(doc, { preview: true, selection });
  } catch (err) {
    vscode.window.showWarningMessage(`tars-chat: could not open ${filePath}: ${(err as Error).message}`);
  }
}

export async function openPath(
  opts: WebviewMessageControllerOptions,
  webview: vscode.Webview,
  typed: Record<string, unknown>,
): Promise<void> {
  await handleChatResourceMessage(opts, webview, {
    type: "openChatResource",
    sessionId: typed.sessionId || opts.surfaceState(webview).currentSessionId,
    href: typed.path,
    literal: true,
  });
}
