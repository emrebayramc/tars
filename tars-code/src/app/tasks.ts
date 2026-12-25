import * as fs from "node:fs";
import * as path from "node:path";

import type { ChatSurface } from "../host";
import type { Page } from "./page";
import type { Shell } from "./shell";
import { PAGES } from "./skin";

interface SessionMessage extends Record<string, unknown> {
  type?: string;
  loading?: boolean;
  background?: boolean;
}

const UPDATES = new Set(["taskUpdate", "contextUpdate", "skillUpdate", "usageUpdate", "modelUpdate"]);
/** The part of a loaded session the Tasks tab shows. */
const LOADED = [
  "type", "sessionId", "background", "loading", "taskList", "objectiveTree", "contextInspector", "skills", "activeModel", "sessionModel", "usage",
];

/** Keeps the Tasks tab on the visible chat's tasks, objective tree, context, skills, and usage. */
export function connectTasks(shell: Shell, handle: (surface: ChatSurface, message: unknown) => Promise<void>): void {
  const { tasks } = shell;
  /** What each chat was told, to repeat when it becomes the visible one. */
  const told = new WeakMap<Page, SessionMessage[]>();
  let shown: Page | undefined;
  const html = fs.readFileSync(path.join(PAGES, "tasks.html"), "utf8");
  tasks.setHtml(() => html);

  function show(): void {
    shown = shell.recentChat;
    void tasks.postMessage({ type: "loadSession", sessionId: "" });
    for (const message of shown && told.get(shown) || []) void tasks.postMessage(message);
  }

  shell.events.on("shown", show);
  shell.events.on("chat-post", (page: Page, message: SessionMessage) => {
    const loaded = message.type === "loadSession" && !message.loading;
    if (!loaded && !UPDATES.has(message.type ?? "")) return;
    // Every page hears about usage and skills in every session.
    if (!loaded && message.sessionId && message.sessionId !== page.sessionId) return;
    const kept = loaded
      ? { ...Object.fromEntries(LOADED.map(name => [name, message[name]])), background: false } as SessionMessage
      : message;
    told.set(page, loaded ? [kept] : [...(told.get(page) ?? []).filter(other => other.type !== kept.type), kept]);
    if (page === shown) void tasks.postMessage(kept);
  });
  tasks.onDidReceiveMessage(message => {
    if ((message as SessionMessage).type === "ready") show();
    else if (shown) void handle(shown, message);
  });
}
