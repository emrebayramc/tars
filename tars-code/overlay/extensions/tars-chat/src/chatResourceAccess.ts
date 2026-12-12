import * as fs from "fs";
import * as vscode from "vscode";

import { OutsideRepositoryError, resolveRepositoryFilePath } from "./repositoryFileAccess";
import type { WebviewMessageControllerOptions } from "./webviewMessageTypes";

export class ChatResourceApprovalRequired extends Error {}

interface Grants {
  key: string;
  paths: Set<string>;
  pending: Map<string, Promise<boolean>>;
}

const grants = new WeakMap<vscode.Webview, Grants>();

export function chatResourceContext(
  opts: WebviewMessageControllerOptions,
  webview: vscode.Webview,
): string {
  const sessionId = opts.surfaceState(webview).currentSessionId;
  return JSON.stringify([opts.serverUrl(), sessionId, opts.repositoryPathForSession(sessionId)]);
}

export async function authorizeChatResource(
  opts: WebviewMessageControllerOptions,
  webview: vscode.Webview,
  file: string,
  requestApproval: boolean,
): Promise<string> {
  const sessionId = opts.surfaceState(webview).currentSessionId;
  const root = opts.repositoryPathForSession(sessionId);
  const key = chatResourceContext(opts, webview);
  const canonical = await fs.promises.realpath(file);
  if (chatResourceContext(opts, webview) !== key) throw new Error("The active chat changed");
  if (root) {
    try {
      return resolveRepositoryFilePath(canonical, root);
    } catch (error) {
      if (!(error instanceof OutsideRepositoryError)) throw error;
    }
  }
  let state = grants.get(webview);
  if (!state || state.key !== key) {
    state = { key, paths: new Set(), pending: new Map() };
    grants.set(webview, state);
  }
  if (state.paths.has(canonical)) return canonical;
  if (!requestApproval) throw new ChatResourceApprovalRequired("This file is outside the chat's repository");
  let pending = state.pending.get(canonical);
  if (!pending) {
    pending = Promise.resolve(vscode.window.showWarningMessage(
      "Allow this chat to open and preview this external file?",
      { modal: true, detail: `${canonical}\n\nOnly this exact path is allowed, while this chat view remains open. Repository tool permissions do not change.` },
      "Allow file",
    )).then(choice => choice === "Allow file");
    state.pending.set(canonical, pending);
  }
  try {
    const allowed = await pending;
    if (chatResourceContext(opts, webview) !== key) throw new Error("The active chat changed");
    if (!allowed) throw new ChatResourceApprovalRequired("File access was not approved");
    // Keep the grant on the canonical file shown by the native prompt, not a symlink alias.
    state.paths.add(canonical);
    return canonical;
  } finally {
    state.pending.delete(canonical);
  }
}
