import type { BrowserType, ConnectOverCDPTransport } from "playwright-core";

interface TargetInfo { targetId: string; type: string; subtype?: string; title: string; url: string; }
interface Packet {
  id?: number; method?: string; sessionId?: string; params?: Record<string, any>;
  result?: Record<string, any>; error?: { code?: number; message: string };
}

const SENSITIVE_QUERY_KEYS = /^(?:access_token|id_token|refresh_token|token|code|state|sig|signature|secret|key|apikey|api_key|auth|session|session_id|jwt)$/i;

function sanitizeTabUrl(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return rawUrl;
    parsed.hash = "";
    for (const key of [...parsed.searchParams.keys()]) {
      if (SENSITIVE_QUERY_KEYS.test(key)) parsed.searchParams.set(key, "REDACTED");
    }
    return parsed.toString();
  } catch {
    return rawUrl;
  }
}

// Discovery owns the browser socket. Each selected tab gets a separate, detachable
// CDP session; replacing that session must never close Chrome or another user's tab.
export class ChromeTabConnection {
  private nextRequest = 1;
  private requests = new Map<number, (packet?: Packet) => void>();
  private selections = new Map<(packet: Packet) => void, () => void>();
  private targets = new Set<string>();
  private closed = false;

  private constructor(readonly endpoint: string, private socket: WebSocket,
    onDisconnect: (connection: ChromeTabConnection) => void) {
    socket.addEventListener("message", ({ data }) => {
      if (typeof data !== "string") return;
      let packet: Packet;
      try { packet = JSON.parse(data); } catch { this.close(); return; }
      if (typeof packet.id === "number" && !packet.sessionId && this.requests.has(packet.id)) {
        const finish = this.requests.get(packet.id);
        if (typeof finish === "function") finish(packet);
      } else for (const receive of this.selections.keys()) receive(packet);
    });
    socket.addEventListener("close", () => {
      this.closed = true;
      for (const finish of this.requests.values()) finish();
      for (const close of this.selections.values()) close();
      onDisconnect(this);
    });
  }

  static async open(endpoint: string, timeout: number,
    onDisconnect: (connection: ChromeTabConnection) => void) {
    const socket = new WebSocket(endpoint);
    const connection = new ChromeTabConnection(endpoint, socket, onDisconnect);
    try {
      await new Promise<void>((resolve, reject) => {
        const fail = () => finish(new Error("Chrome did not accept the debugging connection. No tabs were accessed."));
        const finish = (error?: Error) => {
          clearTimeout(timer);
          socket.removeEventListener("open", ready);
          socket.removeEventListener("error", fail);
          socket.removeEventListener("close", fail);
          if (error) reject(error); else resolve();
        };
        const ready = () => finish();
        const timer = setTimeout(() => finish(new Error(
          "Timed out opening Chrome's debugging connection. Check Chrome for a permission prompt; no tabs were accessed.",
        )), timeout);
        socket.addEventListener("open", ready);
        socket.addEventListener("error", fail);
        socket.addEventListener("close", fail);
      });
      return connection;
    } catch (error) {
      connection.close();
      throw error;
    }
  }

  close(): void { this.socket.close(); }

  private command(method: string, params: Record<string, unknown>, timeout: number): Promise<Record<string, any>> {
    if (this.closed || this.socket.readyState !== WebSocket.OPEN) throw new Error("Chrome disconnected. Reconnect before continuing.");
    const id = this.nextRequest++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.requests.delete(id);
        reject(new Error(`Chrome's socket opened, but ${method} did not respond before the deadline.`));
      }, timeout);
      this.requests.set(id, packet => {
        clearTimeout(timer);
        this.requests.delete(id);
        if (!packet) reject(new Error(`Chrome disconnected during ${method}.`));
        else if (packet.error) reject(new Error(`Chrome rejected ${method}: ${packet.error.message}`));
        else resolve(packet.result ?? {});
      });
      try { this.socket.send(JSON.stringify({ id, method, params })); }
      catch (error) { this.requests.delete(id); clearTimeout(timer); reject(error); }
    });
  }

  async tabs(timeout: number, selected?: string) {
    const { targetInfos } = await this.command("Target.getTargets", { filter: [{ type: "page" }] }, timeout);
    if (!Array.isArray(targetInfos)) throw new Error("Chrome returned no tab inventory.");
    const tabs = (targetInfos as TargetInfo[]).filter(target => target.type === "page" && !target.subtype);
    this.targets = new Set(tabs.map(tab => tab.targetId));
    return tabs.map(tab => ({ tab_id: tab.targetId, title: tab.title, url: sanitizeTabUrl(tab.url), selected: tab.targetId === selected }));
  }

  async select(chromium: BrowserType, targetId: string, timeout: number) {
    if (!this.targets.has(targetId)) throw new Error("Unknown Chrome tab ID. List tabs and select a current ID.");
    const deadline = Date.now() + timeout;
    const { sessionId: root } = await this.command("Target.attachToBrowserTarget", {}, timeout);
    if (typeof root !== "string" || !root) throw new Error("Chrome did not grant a debugging session.");
    const sessions = new Set<string>([root]);
    const browserSessions = new Set<string>([root]);
    const browserAttachRequests = new Set<number>();
    const pending = new Map<number, string>();
    let initializing = true;
    let lastRejection: string | undefined;
    const transport: ConnectOverCDPTransport = {
      send: message => {
        const raw = message as Packet;
        if (!this.selections.has(receive) || this.socket.readyState !== WebSocket.OPEN) {
          throw new Error("The selected Chrome debugging session has disconnected.");
        }
        const packet = { ...raw, sessionId: raw.sessionId || root };
        // Playwright normally auto-attaches to every open page at startup.
        // Attach the chosen page instead; its own frame/worker sessions are unchanged.
        if (!raw.sessionId && raw.method === "Target.setAutoAttach" && raw.params?.autoAttach === true) {
          packet.method = "Target.attachToTarget";
          packet.params = { targetId, flatten: true };
        }
        if (packet.id !== undefined && packet.method === "Target.attachToBrowserTarget") {
          browserAttachRequests.add(packet.id);
        }
        if (initializing && packet.id !== undefined && packet.method) pending.set(packet.id, packet.method);
        this.socket.send(JSON.stringify(packet));
      },
      close: () => {
        if (!this.selections.delete(receive)) return;
        browserAttachRequests.clear();
        if (this.socket.readyState === WebSocket.OPEN) {
          for (const sessionId of browserSessions) {
            this.socket.send(JSON.stringify({ id: this.nextRequest++, method: "Target.detachFromTarget", params: { sessionId } }));
          }
        }
        browserSessions.clear();
        transport.onclose?.();
      },
    };
    const receive = (packet: Packet) => {
      if (!packet.sessionId && packet.method === "Target.detachedFromTarget" && packet.params?.sessionId === root) {
        transport.close();
        return;
      }
      if (!packet.sessionId || !sessions.has(packet.sessionId)) return;
      if (packet.id !== undefined && browserAttachRequests.delete(packet.id)) {
        const childBrowserSession = packet.result?.sessionId;
        if (typeof childBrowserSession === "string" && childBrowserSession) {
          sessions.add(childBrowserSession);
          browserSessions.add(childBrowserSession);
        }
      }
      if (initializing && packet.id !== undefined) {
        if (packet.error) {
          const code = packet.error.code ?? "error";
          const detail = packet.error.message ? `: ${packet.error.message}` : "";
          lastRejection = `${pending.get(packet.id) ?? "CDP request"} (${code}${detail})`;
        }
        pending.delete(packet.id);
      }
      if (packet.method === "Target.attachedToTarget") sessions.add(packet.params!.sessionId);
      if (packet.method === "Target.detachedFromTarget") {
        sessions.delete(packet.params!.sessionId);
        browserSessions.delete(packet.params!.sessionId);
      }
      transport.onmessage?.(packet.sessionId === root ? { ...packet, sessionId: undefined } : packet);
    };
    this.selections.set(receive, () => transport.close());
    let browser: Awaited<ReturnType<BrowserType["connectOverCDP"]>>;
    try {
      browser = await chromium.connectOverCDP(transport, {
        noDefaults: true, timeout: Math.max(1, deadline - Date.now()),
      });
    } catch (error) {
      const waiting = [...new Set(pending.values())].slice(0, 4).join(", ");
      transport.close();
      const detail = [waiting && `Waiting for: ${waiting}.`, lastRejection && `Chrome rejected: ${lastRejection}.`].filter(Boolean).join(" ");
      const suffix = detail ? ` ${detail}` : "";
      throw new Error(`Chrome tab discovery succeeded, but the selected tab did not initialize.${suffix} ` +
        "No browser action was replayed. List tabs to confirm the selection.", { cause: error });
    } finally {
      initializing = false;
      pending.clear();
    }
    const pages = browser.contexts().flatMap(context => context.pages());
    if (pages.length !== 1) {
      await browser.close().catch(() => undefined);
      throw new Error("The selected Chrome tab is no longer available.");
    }
    return { browser, page: pages[0] };
  }
}
