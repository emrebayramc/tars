import * as fs from "node:fs";
import * as path from "node:path";

import { resolveRepositoryFilePath } from "../repositoryFileAccess";
import { listRepositoryFiles } from "../repositoryFileLister";
import { trackRecentlyViewed } from "../workspaceContext";
import { readChanges, readDiff, type ChangedFile, type ChangeScope } from "./changes";
import type { Shell } from "./shell";
import { createTerminals } from "./terminals";

const MAX_TEXT_BYTES = 2 * 1024 * 1024;
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const IMAGE_TYPES: Record<string, string> = {
  ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
};

export type PanelTab = "changes" | "files" | "terminal" | "tasks";

async function readForViewing(filePath: string): Promise<{ text?: string; image?: string; note?: string }> {
  const { size } = await fs.promises.stat(filePath);
  const imageType = IMAGE_TYPES[path.extname(filePath).toLowerCase()];
  if (size > (imageType ? MAX_IMAGE_BYTES : MAX_TEXT_BYTES)) return { note: "This file is too large to show here." };
  const content = await fs.promises.readFile(filePath);
  if (imageType) return { image: `data:${imageType};base64,${content.toString("base64")}` };
  if (content.includes(0)) return { note: "This file isn’t text, so it can’t be shown here." };
  return { text: content.toString("utf8") };
}

/** The panel on the right: changes, files, terminals, and the session's tasks. */
export function createPanel(shell: Shell, openInEditor: (filePath: string, line?: number) => Promise<void>) {
  const terminals = createTerminals((name, value) => shell.emit(name, value));

  function currentFolder(): string {
    const folder = shell.folder();
    if (!folder) throw new Error("Choose a repository first.");
    return folder;
  }

  /** Show a file. Paths outside the repository come only from TARS itself, such as its own logs. */
  async function view(filePath: string, line?: number): Promise<void> {
    const folder = shell.folder();
    if (folder) trackRecentlyViewed(filePath, await fs.promises.realpath(folder));
    const relative = folder ? path.relative(await fs.promises.realpath(folder), filePath) : filePath;
    shell.emit("view-file", {
      path: filePath, line, name: relative.startsWith("..") || path.isAbsolute(relative) ? filePath : relative,
      ...await readForViewing(filePath),
    });
  }

  const resolve = (name: string) => resolveRepositoryFilePath(name, currentFolder());

  shell.handlePanel({
    changes: (scope: ChangeScope) => readChanges(currentFolder(), scope),
    diff: (scope: ChangeScope, file: ChangedFile) => readDiff(currentFolder(), scope, file),
    files: () => listRepositoryFiles(currentFolder()),
    view: (name: string) => view(resolve(name)),
    edit: (name: string, line?: number) => openInEditor(path.isAbsolute(name) ? name : resolve(name), line),
    terminals: terminals.list,
    "terminal-open": () => terminals.open(currentFolder()),
    "terminal-read": terminals.read,
    "terminal-input": terminals.input,
    "terminal-resize": terminals.resize,
    "terminal-close": terminals.close,
  });

  return {
    view,
    terminals,
    show: (tab: PanelTab) => shell.emit("show-panel", tab),
    toggle: (tab?: PanelTab) => shell.emit("toggle-panel", tab),
  };
}

export type Panel = ReturnType<typeof createPanel>;
