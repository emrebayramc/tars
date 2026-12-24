import * as fs from "fs";
import { host, type ChatSurface } from "./host";

import { parseChatResource } from "./chatResourcePath";
import { authorizeChatResource, ChatResourceApprovalRequired, chatResourceContext } from "./chatResourceAccess";
import { readLocalImage } from "./localImage";
import type { WebviewMessageControllerOptions } from "./webviewMessageTypes";

export async function handleChatResourceMessage(
  opts: WebviewMessageControllerOptions,
  webview: ChatSurface,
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
      if (!await host().openExternal(resource.externalUrl)) {
        throw new Error("The system could not open this link");
      }
    } else if (resource.path) {
      const file = await authorizeChatResource(opts, webview, resource.path, true);
      assertCurrent();
      const stat = await fs.promises.stat(file);
      assertCurrent();
      if (stat.isDirectory()) {
        await host().files.revealFolder(file);
      } else {
        await host().files.open(file, resource.line ? {
          line: Math.max(1, resource.line), column: Math.max(1, resource.column || 1),
        } : undefined);
      }
    }
  } catch (error) {
    if (context !== chatResourceContext(opts, webview) ||
        sessionId !== opts.surfaceState(webview).currentSessionId) return true;
    const detail = error instanceof Error ? error.message : String(error);
    if (preview) await reply({ error: detail, needsApproval: error instanceof ChatResourceApprovalRequired });
    else await host().ui.warn(`tars-chat: could not open resource: ${detail}`);
  }
  return true;
}
