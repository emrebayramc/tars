import { BrowserWindow, dialog, ipcMain, net, protocol, shell, type IpcMainEvent, type WebFrameMain } from "electron";
import { randomUUID } from "node:crypto";
import { EventEmitter } from "node:events";
import * as fs from "node:fs";
import * as path from "node:path";
import { pathToFileURL } from "node:url";

import type { ChatPanelOptions, HostUi, PickItem } from "../host";
import { effortLabel } from "../sessionModelSelection";
import { Page } from "./page";
import { PAGES } from "./skin";

const FILE_NAME = /^[\w-]+(\.[\w-]+)+$/;
/** Files from elsewhere, served next to the window's own page. */
const SHARED_FILES: Record<string, string> = {
  "attachments.js": path.join(PAGES, "..", "media", "attachments.js"),
  "xterm.js": require.resolve("@xterm/xterm/lib/xterm.js"),
  "xterm.css": require.resolve("@xterm/xterm/css/xterm.css"),
  "addon-fit.js": require.resolve("@xterm/addon-fit/lib/addon-fit.js"),
};
/** Chats kept loaded in the background so that switching back is instant. */
const MAX_LOADED_CHATS = 8;

interface Question {
  request: Record<string, unknown>;
  reply(value: unknown): void;
  /** Returns the problem with an answer, if any. */
  validate?(value: string): string | undefined;
}

export interface HomeState {
  repository?: { id: string; name: string; path: string };
  model?: string;
  effort?: string;
  backend: { label: string; online: boolean | undefined; problem?: string; canStart?: boolean; needsSetup?: boolean };
}

const fileFilters = (filters: Record<string, string[]>) =>
  Object.entries(filters).map(([name, extensions]) => ({ name, extensions }));

/** The app window: a frame around the sidebar, the open chats, and the "What's next?" screen. */
export class Shell {
  readonly events = new EventEmitter();
  home: HomeState = { backend: { label: "", online: undefined } };
  readonly sidebar: Page;
  readonly tasks: Page;
  /** The folder the side panel works in. */
  folder: () => string | undefined = () => undefined;
  private window: BrowserWindow | undefined;
  quitting = false;
  /** Whether the window's own page can show questions. */
  private ready = false;
  private readonly pages = new Map<string, Page>();
  private readonly questions = new Map<string, Question>();
  private readonly theme = fs.readFileSync(path.join(PAGES, "theme.css"), "utf8");
  /** The visible page; undefined shows the "What's next?" screen. */
  private active: Page | undefined;
  /** The visible chat, or the one below Settings or an inspector. */
  recentChat: Page | undefined;
  private runningSessions = new Set<string>();
  private updateQueued = false;
  /** The user chose a chat, which opens once the server has sent it. */
  private openingChat = false;
  /** The user searched again before that chat opened, so it must not take the keyboard. */
  private searching = false;
  /** What is typed on the "What's next?" screen. It outlives the window. */
  private draft: { text?: string; files?: unknown[] } = {};

  constructor(private readonly mediaPath: string) {
    this.sidebar = this.addPage("sidebar", "Sessions");
    this.sidebar.onPost(message => this.trackSessions(message));
    this.sidebar.onDidReceiveMessage(message => {
      const { type } = message as { type?: string };
      if (type === "selectSession") {
        this.openingChat = true;
        this.searching = false;
      } else if (type === "desktop.searching") this.searchStarted();
    });
    this.tasks = this.addPage("tasks", "Tasks");
    this.listenToFrames();
  }

  // Window

  async open(): Promise<void> {
    if (this.window) {
      if (this.window.isMinimized()) this.window.restore();
      this.window.show();
      return;
    }
    const window = new BrowserWindow({
      width: 1280, height: 840, minWidth: 720, minHeight: 480,
      title: "TARS", show: false,
      titleBarStyle: process.platform === "darwin" ? "hiddenInset" : "default",
      trafficLightPosition: { x: 16, y: 15 },
      webPreferences: {
        preload: path.join(__dirname, "preload.js"),
        // The preload script gives each TARS page its message bridge.
        nodeIntegrationInSubFrames: true, contextIsolation: true, sandbox: true,
      },
    });
    this.window = window;
    // A Mac app runs without its window. Hiding it keeps what is typed and attached in its pages.
    window.on("close", event => {
      if (process.platform !== "darwin" || this.quitting) return;
      event.preventDefault();
      if (!window.isFullScreen()) {
        window.hide();
        return;
      }
      window.once("leave-full-screen", () => window.hide());
      window.setFullScreen(false);
    });
    window.on("closed", () => {
      this.window = undefined;
      this.detachPages();
      for (const question of this.questions.values()) question.reply(undefined);
      this.questions.clear();
    });
    const { webContents } = window;
    webContents.setWindowOpenHandler(({ url }) => {
      this.openLink(url);
      return { action: "deny" };
    });
    webContents.on("will-frame-navigate", event => {
      if (event.url.startsWith("tars://")) return;
      event.preventDefault();
      this.openLink(event.url);
    });
    webContents.on("did-start-navigation", details => {
      if (details.isMainFrame && !details.isSameDocument) this.detachPages();
    });
    webContents.on("render-process-gone", (_event, details) => {
      console.error(`The TARS window stopped (${details.reason}); reloading it.`);
      this.detachPages();
      webContents.reload();
    });
    await window.loadURL("tars://shell/shell.html");
    window.show();
  }

  get isVisible(): boolean {
    return !!this.window?.isVisible();
  }

  get isOpen(): boolean {
    return !!this.window;
  }

  private detachPages(): void {
    this.ready = false;
    for (const page of this.pages.values()) page.detach();
  }

  private openLink(url: string): void {
    if (/^(https?|mailto):/i.test(url)) void shell.openExternal(url);
  }

  emit(name: string, value?: unknown): void {
    if (this.window && !this.window.isDestroyed()) this.window.webContents.send("shell:event", name, value);
  }

  // Pages

  addPage(kind: Page["kind"], title: string): Page {
    const page = new Page(kind === "sidebar" || kind === "tasks" ? kind : randomUUID(), kind, title, {
      theme: this.theme,
      changed: () => this.changed(),
      activate: target => this.show(target),
    });
    this.pages.set(page.id, page);
    return page;
  }

  get activePage(): Page | undefined {
    return this.active;
  }

  /** Show a page, or the "What's next?" screen without one. */
  show(page: Page | undefined): void {
    const changed = this.active !== page;
    this.active = page;
    if (page?.kind !== "other") this.recentChat = page;
    if (page) page.lastActive = Date.now();
    if (changed && !(page && this.openingChat)) this.searching = false;
    this.openingChat = false;
    this.changed();
    if (changed) {
      this.events.emit("shown");
      page?.activated();
    }
    this.closeIdleChats();
  }

  closePage(page: Page): void {
    if (page === this.sidebar || page === this.tasks || !this.pages.delete(page.id)) return;
    page.close();
    if (this.recentChat === page) this.recentChat = undefined;
    if (this.active !== page) {
      this.changed();
      return;
    }
    this.show(page.kind === "other" ? this.recentChat : undefined);
  }

  private closeIdleChats(): void {
    const loaded = [...this.pages.values()].filter(page => page.kind === "chat");
    const idle = loaded.filter(page => page !== this.recentChat && !this.runningSessions.has(page.sessionId) && !hasUnsentText(page))
      .sort((left, right) => left.lastActive - right.lastActive);
    for (const page of idle.slice(0, Math.max(0, loaded.length - MAX_LOADED_CHATS))) this.closePage(page);
  }

  /** The sidebar receives every session change, so watch what it is told. */
  private trackSessions(message: unknown): void {
    const { type, activeSessionIds, sessionId, sessionIds } = message as {
      type?: string; activeSessionIds?: string[]; sessionId?: string; sessionIds?: string[];
    };
    if (type === "sessionActivity") this.runningSessions = new Set(activeSessionIds);
    if (type !== "sessionDeleted" && type !== "repositoryDeleted") return;
    const deleted = new Set(type === "sessionDeleted" ? [sessionId] : sessionIds);
    for (const page of [...this.pages.values()]) {
      if (page.kind === "chat" && deleted.has(page.sessionId)) this.closePage(page);
    }
  }

  changed(): void {
    if (this.updateQueued) return;
    this.updateQueued = true;
    setImmediate(() => {
      this.updateQueued = false;
      const { home, active } = this;
      this.emit("state", {
        active: active?.id,
        folder: this.folder(),
        searching: this.searching,
        home: { repository: home.repository?.name, model: home.model, effort: home.effort && effortLabel(home.effort), backend: home.backend },
        pages: [...this.pages.values()].filter(page => page.html).map(page => ({
          id: page.id, kind: page.kind, title: page.title.replace(/^TARS · /, ""),
        })),
      });
      void this.sidebar.postMessage({ type: "desktop.state", home: !active, backend: home.backend });
    });
  }

  // Frames

  private listenToFrames(): void {
    const pageFor = (frame: WebFrameMain | null): Page | undefined => {
      if (!frame || frame.isDestroyed() || frame.origin !== "tars://page") return undefined;
      return this.pages.get(new URL(frame.url).pathname.replace("/view/", ""));
    };
    const fromShell = (event: { senderFrame: WebFrameMain | null }) => event.senderFrame?.origin === "tars://shell";
    ipcMain.on("page:get-state", event => { event.returnValue = pageFor(event.senderFrame)?.state; });
    ipcMain.on("page:set-state", (event, state) => {
      const page = pageFor(event.senderFrame);
      if (page) page.state = state;
    });
    ipcMain.on("page:message", (event, message) => pageFor(event.senderFrame)?.receive(message));
    ipcMain.on("page:ready", event => {
      const page = pageFor(event.senderFrame);
      if (page && event.senderFrame) page.attach(event.senderFrame);
    });
    ipcMain.handle("shell:start-session", (event, message) =>
      fromShell(event) ? new Promise(resolve => this.events.emit("start-session", message, (started: boolean) => {
        if (started) this.draft = {};
        resolve(started);
      })) : false);
    ipcMain.on("shell:action", (event: IpcMainEvent, action: string, value: unknown) => {
      if (!fromShell(event)) return;
      if (action === "ready") {
        this.ready = true;
        this.emit("draft", this.draft);
        this.changed();
        // Also those a reloaded page has lost.
        for (const { request } of this.questions.values()) this.emit("ask", request);
      }
      else if (action === "draft") Object.assign(this.draft, value);
      else if (action === "focus-message") this.activePage?.focusMessage();
      else if (action === "focus-search") {
        this.active?.cancelFocus();
        void this.sidebar.postMessage({ type: "desktop.search" });
      }
      else if (action === "answer") this.answer(value as { id: string; value: unknown });
      else if (action === "close-page") {
        if (this.active) this.closePage(this.active);
      } else this.events.emit("action", action);
    });
  }

  serve(): void {
    const text = (body: string, type: string) => new Response(body, { headers: { "Content-Type": `${type}; charset=utf-8` } });
    protocol.handle("tars", request => {
      const url = new URL(request.url);
      const [folder, name] = url.pathname.slice(1).split("/");
      if (url.host === "page" && folder === "view") {
        const page = this.pages.get(name);
        if (page) return text(page.html, "text/html");
      }
      const file = url.host === "shell" ? folder : name;
      if (url.host === "shell" && Object.hasOwn(SHARED_FILES, file)) return net.fetch(pathToFileURL(SHARED_FILES[file]).toString());
      const root = url.host === "page" && folder === "media" ? this.mediaPath : PAGES;
      if (!FILE_NAME.test(file ?? "")) return new Response("Not found", { status: 404 });
      return net.fetch(pathToFileURL(path.join(root, file)).toString());
    });
  }

  // Dialogs

  private ask(kind: string, request: Record<string, unknown>, options: {
    validate?: Question["validate"]; signal?: AbortSignal;
  } = {}): Promise<unknown> {
    if (!this.window || options.signal?.aborted) return Promise.resolve(undefined);
    const id = randomUUID();
    return new Promise(resolve => {
      const cancel = () => {
        this.questions.delete(id);
        this.emit("withdraw", id);
        resolve(undefined);
      };
      const question = { id, kind, ...request };
      this.questions.set(id, {
        request: question,
        validate: options.validate,
        reply: value => {
          options.signal?.removeEventListener("abort", cancel);
          resolve(value ?? undefined);
        },
      });
      options.signal?.addEventListener("abort", cancel, { once: true });
      if (this.ready) this.emit("ask", question);
    });
  }

  private answer({ id, value }: { id: string; value: unknown }): void {
    const question = this.questions.get(id);
    if (!question) return;
    const problem = typeof value === "string" ? question.validate?.(value) : undefined;
    if (problem) {
      this.emit("invalid", { id, problem });
      return;
    }
    this.questions.delete(id);
    this.emit("withdraw", id);
    question.reply(value);
  }

  createUi(options: { createLog: HostUi["createLog"]; folderSelected(folder: string): void }): HostUi {
    const notify = (level: string) => (message: string, ...actions: string[]) =>
      this.ask("notice", { level, message: message.replace(/^tars-chat: /, ""), actions }) as Promise<string | undefined>;
    return {
      info: notify("info"),
      warn: notify("warn"),
      error: notify("error"),
      modal: (level, message, detail, ...actions) =>
        this.ask("modal", { level, message, detail, actions }) as Promise<string | undefined>,
      input: ({ validateInput, ...request }) =>
        this.ask("input", request, { validate: validateInput }) as Promise<string | undefined>,
      pick: async <T extends PickItem>(
        items: readonly T[], request: { title: string; placeHolder?: string; matchOnDescription?: boolean }, signal?: AbortSignal,
      ) => {
        const index = await this.ask("pick", {
          title: request.title, placeHolder: request.placeHolder, matchOnDescription: request.matchOnDescription,
          items: items.map(({ label, description }) => ({ label, description })),
        }, { signal });
        return typeof index === "number" ? items[index] : undefined;
      },
      selectFolder: async buttonLabel => {
        if (!this.window) return undefined;
        const { filePaths: [folder] } = await dialog.showOpenDialog(this.window, { buttonLabel, properties: ["openDirectory"] });
        if (folder) options.folderSelected(folder);
        return folder;
      },
      selectFile: async ({ openLabel, filters }) => {
        if (!this.window) return undefined;
        const { filePaths } = await dialog.showOpenDialog(this.window, {
          buttonLabel: openLabel, filters: fileFilters(filters), properties: ["openFile"],
        });
        return filePaths[0];
      },
      saveFile: async ({ defaultPath, filters, saveLabel }) => {
        if (!this.window) return undefined;
        const { filePath } = await dialog.showSaveDialog(this.window, {
          defaultPath, buttonLabel: saveLabel, filters: fileFilters(filters),
        });
        return filePath || undefined;
      },
      createPanel: ({ viewType, title, preserveFocus }: ChatPanelOptions) => {
        const page = this.addPage(viewType === "tars.llmRequests" ? "other" : "chat", title);
        page.onDidDispose(() => this.closePage(page));
        page.onPost(message => {
          const loaded = message as { type?: string; sessionId?: string; backendScope?: string; background?: boolean };
          // As the page itself does: a new server empties it, and an empty page also shows what loads in the background.
          if (loaded.type === "backendContext" && loaded.backendScope !== page.backendScope) {
            page.backendScope = loaded.backendScope;
            page.sessionId = "";
            this.changed();
          }
          if (loaded.type === "loadSession" && loaded.sessionId && (!loaded.background || !page.sessionId)) {
            page.sessionId = loaded.sessionId;
            this.changed();
          }
          this.events.emit("chat-post", page, message);
        });
        if (preserveFocus) this.changed();
        else this.show(page);
        return page;
      },
      createLog: options.createLog,
    };
  }

  /** Answer what the side panel asks for. */
  handlePanel(handlers: Record<string, (...values: never[]) => unknown>): void {
    ipcMain.handle("shell:panel", (event, method: string, values: unknown[]) => {
      if (event.senderFrame?.origin !== "tars://shell" || !Object.hasOwn(handlers, method)) throw new Error("Unknown request");
      return handlers[method](...values as never[]);
    });
  }

  toggleSidebar(): void {
    this.emit("toggle-sidebar");
  }

  /** Also covers a chat that opened just now, which the window has not shown yet. */
  private searchStarted(): void {
    this.searching = this.openingChat || this.updateQueued;
    this.active?.cancelFocus();
  }

  searchChats(): void {
    this.searchStarted();
    this.emit("search-chats");
  }

  focusMessage(): void {
    this.emit("focus");
  }
}

/** A draft, attachment or queued message exists only in the page, so such a page must stay open. */
function hasUnsentText(page: Page): boolean {
  const drafts = Object.values((page.state?.composerDrafts ?? {}) as Record<string, string>);
  const queued = page.state?.queuedMessages;
  return page.state?.hasFiles === true || drafts.some(draft => draft.trim()) || (Array.isArray(queued) && queued.length > 0);
}
