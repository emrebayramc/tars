import * as path from "path";
import { host, type ChatSurface } from "./host";

import { resolvePath } from "./fileTools";
import { listRepositoryFiles } from "./repositoryFileLister";
import type { WebviewMessageControllerOptions } from "./webviewMessageTypes";
import { handleChatResourceMessage } from "./webviewChatResources";

export function repositoryPathForWebview(
  opts: WebviewMessageControllerOptions,
  webview: ChatSurface,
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
    host().ui.warn("tars-chat: no repository is associated with this session.");
    return;
  }
  const files = await listRepositoryFiles(repositoryRoot);
  if (files.length === 0) {
    host().ui.warn("tars-chat: no files found in this repository.");
    return;
  }
  const repoName = path.basename(repositoryRoot) || repositoryRoot;
  const pick = await host().ui.pick(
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
    host().ui.warn("tars-chat: file action is outside the selected repository.");
    return;
  }
  await host().files.showText(fullPath, { preview: true });
  host().workspace.offerFolder(repositoryRoot);
}

export async function applyCode(
  opts: WebviewMessageControllerOptions,
  webview: ChatSurface,
  typed: Record<string, unknown>,
): Promise<void> {
  const filePath = typed.filePath as string;
  const code = typed.code as string;
  const workspaceRoot = repositoryPathForWebview(opts, webview);
  const fullPath = workspaceRoot ? resolveRepositoryPath(workspaceRoot, filePath) : undefined;
  if (!fullPath) {
    host().ui.warn("tars-chat: file action is outside the selected repository.");
    return;
  }
  await host().files.write(fullPath, new TextEncoder().encode(code));
  await host().files.showText(fullPath, { preview: false });
}

export async function openFileAtLine(
  opts: WebviewMessageControllerOptions,
  webview: ChatSurface,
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
    host().ui.warn("tars-chat: file action is outside the selected repository.");
    return;
  }
  try {
    await host().files.showText(fullPath, { preview: true, lines: { start: startLine, end: endLine } });
  } catch (err) {
    host().ui.warn(`tars-chat: could not open ${filePath}: ${(err as Error).message}`);
  }
}

export async function openPath(
  opts: WebviewMessageControllerOptions,
  webview: ChatSurface,
  typed: Record<string, unknown>,
): Promise<void> {
  await handleChatResourceMessage(opts, webview, {
    type: "openChatResource",
    sessionId: typed.sessionId || opts.surfaceState(webview).currentSessionId,
    href: typed.path,
    literal: true,
  });
}
