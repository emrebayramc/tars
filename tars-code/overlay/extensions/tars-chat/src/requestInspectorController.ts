import { createHash, randomBytes } from "node:crypto";
import { homedir } from "node:os";
import * as vscode from "vscode";
import { requestInspectorHtml } from "./requestInspectorView";
import type { WebviewMessageControllerOptions } from "./webviewMessageTypes";

interface CapturedRequest {
  id: string;
  turn_id: number | null;
  turn_uid: string | null;
  model: string;
  purpose: string;
  captured_at: string;
  method: string;
  endpoint: string;
  api_version: string | null;
  body_bytes: number;
  sha256: string;
}

interface CapturedBody {
  id: string;
  bytes: Uint8Array;
  text: string;
}

export function createRequestInspectorController(opts: WebviewMessageControllerOptions) {
  const panels = new Map<string, vscode.WebviewPanel>();

  function open(source: vscode.Webview, turnUid?: string): void {
    const sessionId = opts.surfaceState(source).currentSessionId;
    if (!sessionId) return;
    const serverUrl = opts.serverUrl();
    const key = JSON.stringify([serverUrl, sessionId, turnUid]);
    const existing = panels.get(key);
    if (existing) {
      existing.reveal(vscode.ViewColumn.Beside);
      return;
    }
    const headers = { ...opts.requestHeaders(source) };
    const baseUrl = `${serverUrl}/api/sessions/${encodeURIComponent(sessionId)}/llm-requests`;
    const panel = vscode.window.createWebviewPanel(
      "tars.llmRequests",
      `TARS Requests: ${turnUid ? "turn " + turnUid.slice(0, 8) : sessionId.slice(0, 8)}`,
      vscode.ViewColumn.Beside,
      { enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [] },
    );
    panels.set(key, panel);
    const lifetime = new AbortController();
    const records = new Map<string, CapturedRequest>();
    let listVersion = 0;
    let selectionVersion = 0;
    let nextBefore: string | null = null;
    let selectedId = "";
    let currentBody: CapturedBody | undefined;

    async function fetchResponse(url: string): Promise<Response> {
      const response = await opts.nodeFetch(url, {
        headers, signal: AbortSignal.any([lifetime.signal, AbortSignal.timeout(30000)]),
      });
      if (!response.ok) {
        let detail = response.status === 404
          ? "Exact request capture is unavailable for this session or backend."
          : "Could not load LLM requests.";
        try {
          const problem = await response.json() as { error?: unknown; capture_error?: { message?: unknown } };
          if (typeof problem.error === "string") detail = problem.error;
          if (typeof problem.capture_error?.message === "string") detail += `: ${problem.capture_error.message}`;
        } catch (error) {
          opts.tarsDiagLine(`request inspector could not read HTTP ${response.status} error details: ${String(error)}`);
        }
        throw new Error(`${detail} (HTTP ${response.status})`);
      }
      return response;
    }

    async function loadList(before?: string): Promise<void> {
      const version = ++listVersion;
      try {
        const url = new URL(baseUrl);
        if (turnUid) url.searchParams.set("turn_uid", turnUid);
        if (before !== undefined) url.searchParams.set("before", String(before));
        const response = await fetchResponse(url.toString());
        const data = await response.json() as {
          session_id: string; records: CapturedRequest[]; next_before: string | null;
          capture_failures?: unknown[];
        };
        if (version !== listVersion || lifetime.signal.aborted) return;
        if (data.session_id !== sessionId || !Array.isArray(data.records)) {
          throw new Error("Invalid LLM request listing.");
        }
        if (before === undefined) records.clear();
        for (const record of data.records) records.set(record.id, record);
        nextBefore = data.next_before;
        await panel.webview.postMessage({
          type: "records", records: data.records,
          captureFailures: data.capture_failures || [],
          nextBefore, append: before !== undefined,
        });
      } catch (error) {
        if (version === listVersion && !lifetime.signal.aborted) throw error;
      }
    }

    async function select(id: string): Promise<void> {
      const metadata = records.get(id);
      if (!metadata) return;
      const version = ++selectionVersion;
      selectedId = id;
      currentBody = undefined;
      try {
        const response = await fetchResponse(`${baseUrl}/${encodeURIComponent(id)}`);
        const bytes = new Uint8Array(await response.arrayBuffer());
        if (version !== selectionVersion || lifetime.signal.aborted) return;
        if (bytes.byteLength !== metadata.body_bytes
            || createHash("sha256").update(bytes).digest("hex") !== metadata.sha256) {
          throw new Error("Captured request payload failed its integrity check.");
        }
        const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
        currentBody = { id, bytes, text };
        await panel.webview.postMessage({ type: "body", id, metadata, body: text });
      } catch (error) {
        if (version === selectionVersion && !lifetime.signal.aborted) throw error;
      }
    }

    async function handle(message: unknown): Promise<void> {
      if (!message || typeof message !== "object") return;
      const item = message as { type?: string; id?: string; before?: string };
      try {
        if (item.type === "ready" || item.type === "refresh") {
          await loadList();
        } else if (item.type === "older" && nextBefore !== null && item.before === nextBefore) {
          await loadList(nextBefore);
        } else if (item.type === "select" && typeof item.id === "string") {
          if (item.id) await select(item.id);
          else {
            ++selectionVersion;
            selectedId = "";
            currentBody = undefined;
          }
        } else if (currentBody && item.id === currentBody.id && item.id === selectedId) {
          if (item.type === "copy") {
            await vscode.env.clipboard.writeText(currentBody.text);
            await panel.webview.postMessage({ type: "copied", id: item.id });
          } else if (item.type === "download") {
            const body = currentBody;
            const destination = await vscode.window.showSaveDialog({
              defaultUri: vscode.Uri.joinPath(vscode.Uri.file(homedir()), `llm-request-${body.id}.json`),
              filters: { JSON: ["json"] }, saveLabel: "Save exact payload",
            });
            if (destination) await vscode.workspace.fs.writeFile(destination, body.bytes);
          }
        }
      } catch (error) {
        if (!lifetime.signal.aborted) {
          await panel.webview.postMessage({
            type: "error", id: item.id, message: String(error),
          });
        }
      }
    }

    const messages = panel.webview.onDidReceiveMessage(message => { void handle(message); });
    panel.onDidDispose(() => {
      lifetime.abort();
      currentBody = undefined;
      records.clear();
      messages.dispose();
      panels.delete(key);
    });
    panel.webview.html = requestInspectorHtml(randomBytes(18).toString("hex"));
  }

  return { open };
}
