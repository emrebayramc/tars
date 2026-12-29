import type { WebFrameMain } from "electron";
import { EventEmitter } from "node:events";

import type { ChatPanel, ChatSurface, Disposable, PageResources } from "../host";
import { listen } from "./store";

const PAGE_RESOURCES: PageResources = { cspSource: "'self'", mediaUri: name => `/media/${name}` };

/** One frame showing TARS UI: the sidebar, the Tasks tab, a chat, or the request inspector. */
export class Page implements ChatSurface, ChatPanel {
  readonly webview: ChatSurface = this;
  html = "";
  /** What the page saved for itself. It outlives the frame. */
  state: Record<string, unknown> | undefined;
  /** The session a chat page shows. */
  sessionId = "";
  /** The server the page was last told about. */
  backendScope: string | undefined;
  lastActive = 0;
  private readonly events = new EventEmitter();
  private frame: WebFrameMain | undefined;
  /** Messages to deliver once the page has loaded. A page closed with its window has none: it reloads its session later. */
  private waiting: unknown[] | undefined = [];
  private closed = false;
  private focusWhenLoaded = false;

  constructor(
    readonly id: string, readonly kind: "sidebar" | "tasks" | "chat" | "other", private currentTitle: string,
    private readonly shell: { theme: string; changed(): void; activate(page: Page): void },
  ) { }

  get title(): string { return this.currentTitle; }
  set title(value: string) {
    this.currentTitle = value;
    this.shell.changed();
  }

  setHtml(build: (page: PageResources) => string): void {
    this.html = build(PAGE_RESOURCES).replace(/<style[^>]*>/, tag => `${tag}${this.shell.theme}`);
  }

  postMessage(message: unknown): Promise<boolean> {
    if (this.closed) return Promise.resolve(false);
    this.events.emit("post", message);
    if (this.waiting) this.waiting.push(message);
    else this.send("page:post", message);
    return Promise.resolve(true);
  }

  click(elementId: string): void {
    this.send("page:click", elementId);
  }

  focusMessage(): void {
    this.focusWhenLoaded = !this.frame;
    this.send("page:focus-message", undefined);
  }

  /** The user went somewhere else before the page was drawn. */
  cancelFocus(): void {
    this.focusWhenLoaded = false;
    this.send("page:cancel-focus", undefined);
  }

  private send(channel: string, value: unknown): void {
    if (this.frame && !this.frame.isDestroyed()) this.frame.send(channel, value);
  }

  attach(frame: WebFrameMain): void {
    this.frame = frame;
    const waiting = this.waiting ?? [];
    this.waiting = undefined;
    for (const message of waiting) this.send("page:post", message);
    if (this.focusWhenLoaded) this.focusMessage();
  }

  detach(): void {
    this.frame = undefined;
  }

  receive(message: unknown): void {
    // A reloading page asks for its session before it can receive the answer.
    if (!this.frame) this.waiting ??= [];
    this.events.emit("message", message);
  }

  reveal(): void {
    this.shell.activate(this);
  }

  activated(): void {
    this.events.emit("activate");
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.detach();
    this.events.emit("dispose");
    this.events.removeAllListeners();
  }

  onPost(listener: (message: unknown) => void): Disposable { return listen(this.events, "post", listener); }
  onDidReceiveMessage(listener: (message: unknown) => void): Disposable { return listen(this.events, "message", listener); }
  onDidActivate(listener: () => void): Disposable { return listen(this.events, "activate", listener); }
  onDidDispose(listener: () => void): Disposable { return listen(this.events, "dispose", listener); }
}
