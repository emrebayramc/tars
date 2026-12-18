import type { IncomingMessage, ServerResponse } from "http";
import { TextDecoder } from "util";

export const MAX_EXTENSION_BODY = 96 * 1024;
export const MAX_EXTENSION_OUTPUT = 64 * 1024;

export function extensionRequestOrigin(request: IncomingMessage, port: number): string {
  const count = (name: string) => request.rawHeaders.filter((_, index) =>
    index % 2 === 0 && request.rawHeaders[index].toLowerCase() === name).length;
  const origin = request.headers.origin;
  if (request.method !== "POST" || count("host") !== 1 || count("origin") !== 1
    || request.headers.host !== `127.0.0.1:${port}`
    || typeof origin !== "string" || !/^chrome-extension:\/\/[a-p]{32}$/.test(origin)
    || request.socket.remoteAddress !== "127.0.0.1") {
    throw new Error("Invalid extension request.");
  }
  return origin;
}

export function sendExtensionJson(response: ServerResponse, status: number, body: object = {}): void {
  if (response.destroyed || response.writableEnded) return;
  // Extension-origin requests only: deliberately do not expose a web CORS surface.
  response.writeHead(status, {
    "Content-Type": "application/json", "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff", "Connection": "close",
  });
  response.end(JSON.stringify(body));
}

export function exactKeys(body: Record<string, unknown>, keys: string[]): boolean {
  return Object.keys(body).length === keys.length && keys.every(key => Object.hasOwn(body, key));
}

export function readExtensionJson(request: IncomingMessage): Promise<Record<string, unknown>> {
  const length = request.headers["content-length"];
  if (!/^application\/json(?:\s*;\s*charset=utf-8)?$/i.test(request.headers["content-type"] || "")
    || (request.headers["content-encoding"] && request.headers["content-encoding"] !== "identity")
    || (length !== undefined && (!/^\d+$/.test(length) || Number(length) > MAX_EXTENSION_BODY))) {
    return Promise.reject(new Error("Invalid JSON body."));
  }
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let size = 0;
    let settled = false;
    const finish = (error?: Error, body?: Record<string, unknown>) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      request.removeListener("data", data);
      request.removeListener("end", end);
      request.removeListener("aborted", aborted);
      request.removeListener("error", aborted);
      if (error) { request.resume(); reject(error); } else resolve(body!);
    };
    const aborted = () => finish(new Error("Incomplete JSON body."));
    const data = (chunk: Buffer) => {
      size += chunk.length;
      if (size > MAX_EXTENSION_BODY) finish(new Error("JSON body too large."));
      else chunks.push(chunk);
    };
    const end = () => {
      try {
        const body: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(Buffer.concat(chunks)));
        if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error("Invalid JSON body.");
        finish(undefined, body as Record<string, unknown>);
      } catch { finish(new Error("Invalid JSON body.")); }
    };
    const timer = setTimeout(() => finish(new Error("JSON body timed out.")), 5000);
    request.on("data", data);
    request.once("end", end);
    request.once("aborted", aborted);
    request.once("error", aborted);
  });
}

export const MANAGED_SCOPE = "all-https";

export function managedPageScope(value: unknown): typeof MANAGED_SCOPE {
  if (value !== MANAGED_SCOPE) throw new Error("Managed pairing requires the all-HTTPS scope.");
  return MANAGED_SCOPE;
}

export function managedHttpsUrl(value: unknown): URL {
  if (typeof value !== "string" || !value.startsWith("https://") || value.length > 4096
    || /[\s\x00-\x1f\x7f\\]/.test(value)) {
    throw new Error("Use an absolute HTTPS URL without whitespace, controls or backslashes.");
  }
  // Inspect the authority before URL parsing can erase ports or normalize hosts.
  const authority = value.slice("https://".length).split(/[/?#]/, 1)[0];
  if (/[%*@]|[^\x00-\x7f]/.test(authority)) {
    throw new Error("Use a canonical HTTPS host without credentials or encoded characters.");
  }
  const url = new URL(value);
  // hostname retains IPv6 brackets but no port, including an explicit :443.
  if (url.protocol !== "https:" || url.port || url.username || url.password || authority !== url.hostname) {
    throw new Error("Use a canonical, credential-free HTTPS URL on the default port.");
  }
  const lastLabel = url.hostname.replace(/\.+$/, "").split(".").at(-1)!;
  if (!url.hostname.startsWith("[") && /^(?:[0-9]+|0x[0-9a-f]+)$/.test(lastLabel)
    && !/^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/.test(url.hostname)) {
    throw new Error("Use a canonical HTTPS host or IP address.");
  }
  return url;
}

export function sharedPageOrigin(value: unknown): string {
  if (typeof value !== "string" || value.length > 2048) throw new Error("Invalid shared origin.");
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol) || url.origin !== value
    || url.username || url.password) throw new Error("Share an HTTP(S) tab with a canonical origin.");
  return url.origin;
}
