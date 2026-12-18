import { randomBytes } from "crypto";
import { chmodSync, closeSync, constants, fstatSync, lstatSync, mkdirSync, openSync, readSync,
  unlinkSync, type Stats } from "fs";
import { createServer, type Server, type Socket } from "net";
import { homedir } from "os";
import { join } from "path";
import { TextDecoder } from "util";
import * as vscode from "vscode";

import { exactKeys, managedPageOrigins } from "./extensionBrowserHttp";

export interface NativePairingScope {
  readonly origins: readonly string[];
  readonly allowFills: boolean;
}

export function nativeBrowserPairingEnabled(): boolean {
  // Read only local process state, never remote hosts or workspace configuration.
  if (process.platform !== "darwin" || vscode.env.remoteName || vscode.env.uiKind !== vscode.UIKind.Desktop) {
    return false;
  }
  const override = process.env.TARS_CHROME_PAIRING_UI;
  if (override !== undefined) return override === "native";
  return persistentNativeOptIn();
}

function persistentNativeOptIn(): boolean {
  const uid = process.getuid?.();
  if (uid === undefined) return false;
  let descriptor: number | undefined;
  try {
    const home = homedir();
    const root = join(home, ".tars");
    const directory = join(root, "chrome-native");
    // Admission never creates or repairs directories or the installer's marker.
    for (const path of [home, root, directory]) {
      const stat = lstatSync(path);
      if (!stat.isDirectory() || stat.isSymbolicLink() || stat.uid !== uid
        || (path === directory ? (stat.mode & 0o7777) !== 0o700 : (stat.mode & 0o022) !== 0)) return false;
    }
    const marker = join(directory, "enabled-v1");
    const before = lstatSync(marker);
    if (!validOptInMarker(before, uid)) return false;
    // No-follow plus descriptor validation avoids trusting a replaced path.
    // Nonblocking open also prevents a replacement FIFO from hanging Desktop.
    descriptor = openSync(marker, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const stat = fstatSync(descriptor);
    if (!validOptInMarker(stat, uid) || stat.dev !== before.dev || stat.ino !== before.ino) return false;
    const content = Buffer.alloc(8);
    const length = readSync(descriptor, content, 0, content.length, 0);
    return length === 7 && content.subarray(0, length).equals(Buffer.from("native\n"));
  } catch {
    // Missing, unreadable or unsafe opt-in is not consent: use manual pairing.
    return false;
  } finally {
    if (descriptor !== undefined) closeSync(descriptor);
  }
}

function validOptInMarker(stat: Stats, uid: number): boolean {
  return stat.isFile() && !stat.isSymbolicLink() && stat.uid === uid
    && (stat.mode & 0o7777) === 0o600 && stat.size === 7;
}

function userDirectory(path: string, uid: number, privateMode: boolean): void {
  try { mkdirSync(path, { mode: 0o700 }); }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
  }
  const stat = lstatSync(path);
  if (!stat.isDirectory() || stat.isSymbolicLink() || stat.uid !== uid
    || (privateMode ? (stat.mode & 0o777) !== 0o700 : (stat.mode & 0o022) !== 0)) {
    throw new Error("Native pairing requires a trusted user-owned directory.");
  }
}

// Exists only while one explicit extension connection is pending. The code is
// obtained on demand and written only to the local helper's socket.
export class ExtensionBrowserNative {
  private server?: Server;
  private sockets = new Set<Socket>();
  private path?: string;
  private identity?: Stats;
  private closed = false;

  constructor(private approve: (scope: NativePairingScope) => string | undefined,
    private failed: () => void) {}

  async start(): Promise<void> {
    const uid = process.getuid?.();
    if (uid === undefined || !nativeBrowserPairingEnabled()) throw new Error("Native pairing is unavailable.");
    const home = homedir();
    const homeStat = lstatSync(home);
    if (!homeStat.isDirectory() || homeStat.isSymbolicLink() || homeStat.uid !== uid
      || (homeStat.mode & 0o022) !== 0) throw new Error("Native pairing requires a trusted local home.");
    const root = join(home, ".tars");
    userDirectory(root, uid, false);
    const directory = join(root, "chrome-native");
    userDirectory(directory, uid, true);
    if (this.closed) throw new Error("Native pairing stopped.");
    this.path = join(directory, `pending-${randomBytes(16).toString("hex")}.sock`);
    const server = createServer(socket => this.accept(socket));
    this.server = server;
    server.maxConnections = 8;
    server.on("error", () => { this.close(); this.failed(); });
    await new Promise<void>((resolve, reject) => {
      const fail = () => reject(new Error("Could not open the native pairing listener."));
      server.once("error", fail);
      server.listen(this.path!, () => {
        server.removeListener("error", fail);
        try {
          this.identity = lstatSync(this.path!);
          if (!this.identity.isSocket() || this.identity.uid !== uid) throw new Error("Invalid native listener.");
          chmodSync(this.path!, 0o600);
          if (this.closed) throw new Error("Native pairing stopped.");
          resolve();
        } catch { this.close(); fail(); }
      });
    });
  }

  private accept(socket: Socket): void {
    if (this.closed) { socket.destroy(); return; }
    this.sockets.add(socket);
    socket.once("close", () => this.sockets.delete(socket));
    socket.on("error", () => socket.destroy());
    let buffer: Buffer = Buffer.alloc(0);
    let finished = false;
    const reply = (body: { pairingCode: string } | { error: string }) => {
      if (finished) return;
      finished = true;
      clearTimeout(deadline);
      buffer = Buffer.alloc(0);
      socket.end(JSON.stringify(body) + "\n");
    };
    socket.setTimeout(10_000, () => socket.destroy());
    // Absolute deadline: trickling bytes cannot keep a pending request alive.
    const deadline = setTimeout(() => reply({ error: "Native pairing request timed out." }), 5000);
    socket.once("close", () => clearTimeout(deadline));
    socket.on("data", (chunk: Buffer) => {
      if (finished) return;
      if (buffer.length + chunk.length > 20 * 1024) {
        reply({ error: "Native pairing request too large." }); return;
      }
      buffer = Buffer.concat([buffer, chunk]);
      const newline = buffer.indexOf(10);
      if (newline < 0) return;
      try {
        if (newline !== buffer.length - 1) throw new Error("Expected one JSON line.");
        const value: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(buffer.subarray(0, newline)));
        if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid request.");
        const body = value as Record<string, unknown>;
        if (!exactKeys(body, ["origins", "allowFills"]) || typeof body.allowFills !== "boolean") {
          throw new Error("Invalid scope.");
        }
        const scope = Object.freeze({ origins: managedPageOrigins(body.origins), allowFills: body.allowFills });
        const code = this.approve(scope);
        reply(code ? { pairingCode: code } : { error: "No unclaimed pending native pairing." });
      } catch { reply({ error: "Invalid native managed scope." }); }
    });
    socket.on("end", () => { if (!finished) reply({ error: "Incomplete native pairing request." }); });
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.server?.close();
    for (const socket of this.sockets) socket.destroy();
    this.sockets.clear();
    if (this.path && this.identity) {
      try {
        const stat = lstatSync(this.path);
        // Never remove a replacement file or another session's listener.
        if (stat.isSocket() && stat.dev === this.identity.dev && stat.ino === this.identity.ino) unlinkSync(this.path);
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== "ENOENT") this.failed();
      }
    }
  }
}
