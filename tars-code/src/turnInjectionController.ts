import { describeError } from "./backendConfig";
import type { ChatSurface } from "./host";
import { randomUUID } from "crypto";

export interface TurnInjectionControllerOptions {
  surfaceState: (webview: ChatSurface) => { currentSessionId?: string };
  serverUrl: () => string;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview: ChatSurface) => Record<string, string>;
}

interface FileAttachment {
  name: string;
  mime: string;
  data: string;
}

export function createTurnInjectionController(
  opts: TurnInjectionControllerOptions,
): (webview: ChatSurface, text: string, files?: FileAttachment[], messageId?: string, requestedSessionId?: string) => Promise<void> {
  return async (webview, text, files, messageId = randomUUID(), requestedSessionId) => {
    const message = text.trim();
    const attachments = (files ?? []).filter((file) => file.mime.startsWith("image/") && file.data);
    const sessionId = opts.surfaceState(webview).currentSessionId;
    if ((!message && attachments.length === 0) || !sessionId || (requestedSessionId && requestedSessionId !== sessionId)) {
      webview.postMessage({
        type: "turnInjectionError",
        messageId,
        sessionId: requestedSessionId,
        definitive: true,
        text: "Open the intended active chat turn before sending this message.",
      });
      return;
    }

    let definitive = false;
    try {
      const response = await opts.nodeFetch(
        `${opts.serverUrl()}/api/sessions/${encodeURIComponent(sessionId)}/turn-injections`,
        {
          method: "POST",
          headers: { ...opts.requestHeaders(webview), "Content-Type": "application/json" },
          body: JSON.stringify({ message, files: attachments, message_id: messageId }),
          signal: AbortSignal.timeout(30_000),
        },
      );
      const payload = await response.json() as { error?: string; message_id?: string };
      if (!response.ok) {
        definitive = [400, 401, 403, 404, 409, 413].includes(response.status);
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      if (payload.message_id !== messageId) {
        throw new Error("The server did not acknowledge this message ID.");
      }
      webview.postMessage({ type: "turnInjectionAccepted", sessionId, messageId });
    } catch (error) {
      webview.postMessage({
        type: "turnInjectionError",
        sessionId,
        messageId,
        definitive,
        text: `${definitive ? "Could not send" : "Delivery unconfirmed"}: ${describeError(error)}`,
      });
    }
  };
}
