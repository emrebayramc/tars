import * as fs from "fs";
import * as vscode from "vscode";

import { parseChatResource } from "./chatResourcePath";
import { authorizeChatResource, ChatResourceApprovalRequired, chatResourceContext } from "./chatResourceAccess";
import { readLocalImage } from "./localImage";
import type { WebviewMessageControllerOptions } from "./webviewMessageTypes";

export async function handleChatResourceMessage(
  opts: WebviewMessageControllerOptions,
  webview: vscode.Webview,
  message: Record<string, unknown>,
): Promise<boolean> {
  const preview = message.type === "resolveChatImage" || message.type === "approveChatImage";
  if (!preview && message.type !== "openChatResource") return false;
  const sessionId = String(message.sessionId || "");
  const context = chatResourceContext(opts, webview);
  const assertCurrent = () => {
    if (!sessionId || sessionId !== opts.surfaceState(webview).currentSessionId ||
        context !== chatResourceContext(opts, webview)) throw new Error("The active chat changed");
  };
  const reply = (payload: Record<string, unknown>) => {
    assertCurrent();
    return webview.postMessage({
      type: "chatImageResolved", sessionId, requestId: message.requestId, ...payload,
    });
  };
  try {
    assertCurrent();
    const resource = parseChatResource(
      String(message.href || ""),
      opts.repositoryPathForSession(sessionId),
      message.literal === true,
    );
    if (preview) {
      if (!resource.path) throw new Error("Only local images use the image preview bridge");
      const file = await authorizeChatResource(opts, webview, resource.path, message.type === "approveChatImage");
      assertCurrent();
      const image = await readLocalImage(file);
      await reply({ dataUrl: image.dataUrl });
    } else if (resource.externalUrl) {
      if (!await vscode.env.openExternal(vscode.Uri.parse(resource.externalUrl))) {
        throw new Error("The system could not open this link");
      }
    } else if (resource.path) {
      const file = await authorizeChatResource(opts, webview, resource.path, true);
      assertCurrent();
      const uri = vscode.Uri.file(file);
      const stat = await fs.promises.stat(file);
      assertCurrent();
      if (stat.isDirectory()) {
        await vscode.commands.executeCommand("revealInExplorer", uri);
      } else {
        const options: vscode.TextDocumentShowOptions = { preview: true };
        if (resource.line) {
          const line = Math.max(0, resource.line - 1);
          const column = Math.max(0, (resource.column || 1) - 1);
          options.selection = new vscode.Range(line, column, line, column);
        }
        await vscode.commands.executeCommand("vscode.open", uri, options);
      }
    }
  } catch (error) {
    if (context !== chatResourceContext(opts, webview) ||
        sessionId !== opts.surfaceState(webview).currentSessionId) return true;
    const detail = error instanceof Error ? error.message : String(error);
    if (preview) await reply({ error: detail, needsApproval: error instanceof ChatResourceApprovalRequired });
    else await vscode.window.showWarningMessage(`tars-chat: could not open resource: ${detail}`);
  }
  return true;
}
