import { randomBytes, randomUUID, timingSafeEqual } from "crypto";
import { createServer, type IncomingMessage, type ServerResponse } from "http";
import type { Socket } from "net";
import * as vscode from "vscode";

import { extensionActionNeedsConfirmation, extensionBrowserArgs } from "./extensionBrowserActions";
import { ExtensionBrowserNative, nativeBrowserPairingEnabled, type NativePairingScope } from "./extensionBrowserNative";
import { exactKeys, extensionRequestOrigin, MAX_EXTENSION_OUTPUT, readExtensionJson,
  managedPageOrigins, sendExtensionJson, sharedPageOrigin } from "./extensionBrowserHttp";

interface Action {
  id: string;
  name: string;
  args: Record<string, unknown>;
  delivered: boolean;
  authorized: boolean;
  verifyActive?: () => Promise<boolean>;
  finish: (ok: boolean, text: string) => void;
  fail: (error: Error) => void;
  timer: ReturnType<typeof setTimeout>;
}

interface Poll {
  response: ServerResponse;
  timer: ReturnType<typeof setTimeout>;
}

// One listener and one outstanding action per editor browser session. The pairing
// code goes only to the host modal or opted-in native helper; the ongoing token
// goes only to Chrome's /pair.
export class ExtensionBrowserBridge {
  private server = createServer((request, response) => {
    void this.handle(request, response).catch(() => sendExtensionJson(response, 400));
  });
  private sockets = new Set<Socket>();
  private code = randomBytes(16).toString("hex");
  private token?: string;
  private extensionOrigin?: string;
  private origin?: string;
  private managedOrigins?: readonly string[];
  private allowFills = false;
  private port = 0;
  private closed = false;
  private started?: Promise<void>;
  private expiresAt = 0;
  private expiry?: ReturnType<typeof setTimeout>;
  private idle?: ReturnType<typeof setTimeout>;
  private pollLiveness?: ReturnType<typeof setTimeout>;
  private poll?: Poll;
  private action?: Action;
  private pairingDisplayed = false;
  private readonly nativeMode = nativeBrowserPairingEnabled();
  private native?: ExtensionBrowserNative;
  private nativeStarted?: Promise<void>;
  private nativeScope?: NativePairingScope;

  constructor(private onDisconnect: () => void) {
    this.server.headersTimeout = 5000;
    this.server.requestTimeout = 5000;
    this.server.keepAliveTimeout = 1000;
    this.server.maxHeadersCount = 24;
    this.server.maxConnections = 8;
    this.server.on("connection", socket => {
      this.sockets.add(socket);
      socket.setTimeout(15_000, () => socket.destroy());
      socket.once("close", () => this.sockets.delete(socket));
    });
    this.server.on("clientError", (_, socket) => socket.destroy());
    this.server.on("upgrade", (_, socket) => socket.destroy());
    this.server.on("error", () => this.close("The extension listener failed. Reconnect explicitly."));
  }

  get connected(): boolean { return !this.closed && !!this.token; }
  get isClosed(): boolean { return this.closed; }
  get sharedOrigin(): string {
    if (!this.connected || !this.origin) throw new Error("Share a tab in TARS for Chrome before using browser tools.");
    return this.origin;
  }

  async connect(): Promise<string> {
    if (this.closed) throw new Error("The extension bridge closed. Reconnect explicitly.");
    if (vscode.env.remoteName || vscode.env.uiKind !== vscode.UIKind.Desktop) {
      this.close("Private pairing requires a local TARS Desktop extension host.");
      throw new Error("Use TARS Desktop locally on Chrome's computer for private pairing. No code was sent to chat.");
    }
    this.started ??= new Promise<void>((resolve, reject) => {
      const fail = () => reject(new Error("Could not open the extension loopback listener."));
      this.server.once("error", fail);
      this.server.listen(0, "127.0.0.1", () => {
        this.server.removeListener("error", fail);
        if (this.closed) {
          this.server.close();
          reject(new Error("The browser session stopped before pairing."));
          return;
        }
        const address = this.server.address();
        if (!address || typeof address === "string" || address.address !== "127.0.0.1") {
          this.close("Invalid loopback listener.");
          fail();
          return;
        }
        this.port = address.port;
        this.expiresAt = Date.now() + 120_000;
        this.expiry = setTimeout(() => this.close("Pairing expired. Reconnect explicitly."), 120_000);
        resolve();
      });
    });
    await this.started;
    if (this.closed) throw new Error("The browser session stopped before pairing.");
    if (this.connected) {
      const lifecycle = " Confirmation window: 25 seconds; action deadline: at most 29 seconds. "
        + "Connection expires after 10 minutes idle or 40 seconds without extension polling.";
      if (!this.managedOrigins) return "TARS for Chrome is connected to the shared tab (tab_id: shared)." + lifecycle;
      return "TARS for Chrome is connected in managed mode. Only session-created tabs are available; "
        + "use browser_tabs or browser_navigate with tab_id: new. Select only returned managed handles. "
        + "Permitted origins: " + this.managedOrigins.join(", ") + ". "
        + (this.allowFills ? "Eligible ordinary fills may skip panel confirmation. " : "Ordinary fills require Allow once in Chrome. ")
        + "Clicks and Enter retain confirmation; secret fields stay blocked. Operator policies still apply."
        + lifecycle;
    }
    if (this.nativeMode) {
      this.nativeStarted ??= this.startNativePairing();
      await this.nativeStarted;
      if (this.closed) throw new Error("Native pairing stopped. Reconnect explicitly.");
      return "Native Chrome pairing is pending on this trusted local Mac. Use TARS for Chrome to approve managed HTTPS origins and fill consent. "
        + `Pairing expires in ${Math.max(0, Math.ceil((this.expiresAt - Date.now()) / 1000))} seconds. `
        + "Only session-created managed tabs are available; no pairing code is shown or returned to chat.";
    }
    if (!this.pairingDisplayed) {
      this.pairingDisplayed = true;
      // Host-native modal only: never send the credential to the chat webview or tool result.
      void vscode.window.showInformationMessage("TARS private Chrome pairing", {
        modal: true,
        detail: `Enter this code in TARS for Chrome, then choose Share this tab or opt in to managed tabs:\n\n${this.port}.${this.code}\n\n`
          + "Shared mode exposes only that tab. Managed mode starts with no tabs and can open and select session-created tabs "
          + "only on the HTTPS origins you approve in Chrome. Ordinary fills require Allow once unless you consent to eligible fills without a prompt; field blocks and tool approvals still apply. "
          + "Expires two minutes after the pairing request. Do not copy it to chat.",
      }, "Done", "Cancel pairing").then(choice => {
        if (!this.closed && !this.connected && choice !== "Done") {
          this.close("Private pairing cancelled. Reconnect explicitly.");
        }
      }, () => this.close("Private pairing display failed. Use a local TARS Desktop host and reconnect explicitly."));
    }
    return "Use the private TARS Desktop modal to enter the code in TARS for Chrome, then share one tab or opt in to managed tabs and origins. "
      + `This code expires in ${Math.max(0, Math.ceil((this.expiresAt - Date.now()) / 1000))} seconds. `
      + "Managed mode starts with no tabs and controls only session-created tabs on approved HTTPS origins. No Chrome debugging endpoint is used.";
  }

  private async startNativePairing(): Promise<void> {
    this.native = new ExtensionBrowserNative(scope => {
      if (this.closed || this.token || this.nativeScope || Date.now() >= this.expiresAt) return undefined;
      this.nativeScope = scope;
      return `${this.port}.${this.code}`;
    }, () => this.close("Native pairing listener failed. Reconnect explicitly."));
    try { await this.native.start(); }
    catch {
      this.close("Native pairing listener could not start. Reconnect explicitly.");
      throw new Error("Native pairing requires a private local macOS listener. No code was displayed.");
    }
  }

  close(reason = "TARS for Chrome disconnected. Reconnect explicitly; no action was retried.", preserveSocket?: Socket): void {
    if (this.closed) return;
    this.closed = true;
    this.native?.close();
    this.nativeScope = undefined;
    clearTimeout(this.expiry);
    clearTimeout(this.idle);
    clearTimeout(this.pollLiveness);
    this.managedOrigins = undefined;
    this.allowFills = false;
    this.origin = undefined;
    this.extensionOrigin = undefined;
    this.code = "";
    this.token = undefined;
    const action = this.action;
    this.action = undefined;
    if (action) { clearTimeout(action.timer); action.fail(new Error(reason)); }
    const poll = this.poll;
    this.poll = undefined;
    if (poll) { clearTimeout(poll.timer); sendExtensionJson(poll.response, 410); }
    this.server.close();
    for (const socket of this.sockets) if (socket !== preserveSocket) socket.destroy();
    this.onDisconnect();
  }

  private touch(): void {
    clearTimeout(this.idle);
    // Long polling is transport liveness, not user/browser activity.
    this.idle = setTimeout(() => this.close("The shared tab was idle for 10 minutes. Reconnect explicitly."), 600_000);
  }

  private pollingAlive(): void {
    clearTimeout(this.pollLiveness);
    this.pollLiveness = setTimeout(() => this.close("The extension polling connection timed out. Reconnect explicitly."), 40_000);
  }

  private authenticated(token: unknown, origin: string): boolean {
    return !this.closed && origin === this.extensionOrigin && typeof token === "string"
      && /^[0-9a-f]{64}$/.test(token) && !!this.token
      && timingSafeEqual(Buffer.from(token), Buffer.from(this.token));
  }

  private deliver(): void {
    const action = this.action;
    const poll = this.poll;
    if (!action || action.delivered || !poll) return;
    this.poll = undefined;
    if (poll.response.destroyed || poll.response.writableEnded) { clearTimeout(poll.timer); return; }
    clearTimeout(poll.timer);
    // Mark before writing: a lost response must never replay a browser action.
    action.delivered = true;
    this.pollingAlive();
    poll.response.once("close", () => {
      if (!poll.response.writableFinished) this.close("The action delivery was interrupted. No action was retried.");
    });
    sendExtensionJson(poll.response, 200, { id: action.id, name: action.name, args: action.args });
  }

  execute(name: string, args: Record<string, unknown>, timeout: number, verifyActive?: () => Promise<boolean>): Promise<string> {
    if (!this.connected) throw new Error("TARS for Chrome is not paired. Share a tab or reconnect explicitly.");
    if (this.action) throw new Error("A Chrome extension action is already pending. It was not replaced.");
    // Scope comes only from authenticated pairing; Chrome applies fill consent
    // to prompt skipping, never to field eligibility or tool authorization.
    args = extensionBrowserArgs(name, args, this.sharedOrigin, this.managedOrigins);
    this.touch();
    return new Promise((resolve, reject) => {
      const action: Action = {
        id: randomUUID(), name, args, delivered: false, authorized: false, verifyActive,
        finish: (ok, text) => { if (ok) resolve(text); else resolve(`ERROR: ${text}`); },
        fail: reject,
        timer: setTimeout(() => this.close("The shared-tab action timed out. Its outcome is unknown; no action was retried."), timeout),
      };
      this.action = action;
      this.deliver();
    });
  }

  private async handle(request: IncomingMessage, response: ServerResponse): Promise<void> {
    if (this.closed) { sendExtensionJson(response, 410); return; }
    const origin = extensionRequestOrigin(request, this.port);
    if (!["/pair", "/next", "/authorize", "/result", "/stop"].includes(request.url || "")) {
      sendExtensionJson(response, 404); return;
    }
    const body = await readExtensionJson(request);
    if (response.destroyed || request.aborted) return;
    if (this.closed) { sendExtensionJson(response, 410); return; }
    if (request.url === "/pair") {
      const managed = Object.hasOwn(body, "managedOrigins");
      const pairKeys = managed ? ["code", "origin", "managedOrigins", ...(Object.hasOwn(body, "allowFills") ? ["allowFills"] : [])]
        : ["code", "origin"];
      if (this.token || Date.now() >= this.expiresAt || !exactKeys(body, pairKeys)
        || typeof body.code !== "string" || !/^[0-9a-f]{32}$/.test(body.code)
        || !timingSafeEqual(Buffer.from(body.code), Buffer.from(this.code))) {
        sendExtensionJson(response, 403); return;
      }
      const sharedOrigin = sharedPageOrigin(body.origin);
      const managedOrigins = managed ? managedPageOrigins(body.managedOrigins) : undefined;
      if (managedOrigins && (sharedOrigin !== managedOrigins[0]
        || (Object.hasOwn(body, "allowFills") && typeof body.allowFills !== "boolean"))) {
        sendExtensionJson(response, 400); return;
      }
      // Native consent belongs to this pending code, never a workspace or a
      // remembered site grant. Require the identical ordered scope and boolean.
      if (this.nativeMode && (!this.nativeScope || !managedOrigins
        || !Object.hasOwn(body, "allowFills") || body.allowFills !== this.nativeScope.allowFills
        || managedOrigins.length !== this.nativeScope.origins.length
        || managedOrigins.some((item, index) => item !== this.nativeScope!.origins[index]))) {
        sendExtensionJson(response, 403); return;
      }
      this.origin = sharedOrigin;
      this.managedOrigins = managedOrigins;
      this.allowFills = managed && body.allowFills === true;
      this.extensionOrigin = origin;
      this.token = randomBytes(32).toString("hex");
      this.code = "";
      this.native?.close();
      this.nativeScope = undefined;
      clearTimeout(this.expiry);
      this.touch();
      this.pollingAlive();
      response.once("close", () => {
        if (!response.writableFinished) this.close("Pairing response was interrupted. Reconnect explicitly.");
      });
      sendExtensionJson(response, 200, { token: this.token, ...(managed ? { managed: true } : {}) });
      return;
    }
    if (!this.authenticated(body.token, origin)) { sendExtensionJson(response, 403); return; }
    if (request.url === "/next") {
      if (!exactKeys(body, ["token"])) { sendExtensionJson(response, 400); return; }
      if (this.poll) { sendExtensionJson(response, 409); return; }
      this.pollingAlive();
      const poll: Poll = { response, timer: setTimeout(() => {
        if (this.poll !== poll) return;
        this.poll = undefined;
        this.pollingAlive();
        sendExtensionJson(response, 200);
      }, 12_000) };
      this.poll = poll;
      response.once("close", () => {
        if (this.poll === poll) {
          this.poll = undefined;
          clearTimeout(poll.timer);
          this.close("The extension disconnected during polling. Reconnect explicitly.");
        }
      });
      this.deliver();
      return;
    }
    if (request.url === "/stop") {
      if (!exactKeys(body, ["token"])) { sendExtensionJson(response, 400); return; }
      sendExtensionJson(response, 200);
      this.close(undefined, request.socket);
      return;
    }
    const action = this.action;
    if (request.url === "/authorize") {
      if (!exactKeys(body, ["token", "id"]) || !action?.delivered || action.id !== body.id
        || !extensionActionNeedsConfirmation(action.name, !!this.managedOrigins) || action.authorized || !action.verifyActive
        || !(await action.verifyActive()) || this.closed || this.action !== action || action.authorized) {
        sendExtensionJson(response, 409); return;
      }
      action.authorized = true;
      sendExtensionJson(response, 200);
      return;
    }
    if (!exactKeys(body, ["token", "id", "ok", "text"]) || !action?.delivered
      || typeof body.id !== "string" || body.id !== action.id || typeof body.ok !== "boolean"
      || (body.ok && extensionActionNeedsConfirmation(action.name, !!this.managedOrigins) && !action.authorized)
      || typeof body.text !== "string" || Buffer.byteLength(body.text, "utf8") > MAX_EXTENSION_OUTPUT
      || body.text.includes(this.token!)) {
      sendExtensionJson(response, 400); return;
    }
    this.action = undefined;
    clearTimeout(action.timer);
    this.touch();
    sendExtensionJson(response, 200);
    action.finish(body.ok, body.text);
  }
}
