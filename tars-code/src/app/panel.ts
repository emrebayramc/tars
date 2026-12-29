import * as fs from "node:fs";
import * as path from "node:path";

import { describeError } from "../backendConfig";
import { resolveRepositoryFilePath } from "../repositoryFileAccess";
import { listRepositoryFiles } from "../repositoryFileLister";
import { decodeText } from "../textEncoding";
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
  const found = await fs.promises.stat(filePath);
  if (found.isDirectory()) return { note: "This is a folder." };
  const { size } = found;
  const imageType = IMAGE_TYPES[path.extname(filePath).toLowerCase()];
  if (size > (imageType ? MAX_IMAGE_BYTES : MAX_TEXT_BYTES)) return { note: "This file is too large to show here." };
  const content = await fs.promises.readFile(filePath);
  if (imageType) return { image: `data:${imageType};base64,${content.toString("base64")}` };
  if (content.includes(0)) return { note: "This file isn’t text, so it can’t be shown here." };
  return { text: decodeText(content).text };
}

/** The panel on the right: changes, files, terminals, and the session's tasks. */
export function createPanel(shell: Shell, openInEditor: (filePath: string, line?: number) => Promise<void>) {
  const terminals = createTerminals((name, value) => shell.emit(name, value));

  function currentFolder(): string {
    const folder = shell.folder();
    if (!folder) throw new Error("Choose a repository first.");
    if (!fs.existsSync(folder)) throw new Error(`Can’t find ${folder}. It may have been moved, renamed or deleted.`);
    return folder;
  }

  /** The file in the Files tab, and its state when it was last read. */
  let viewed: { path: string; version: string } | undefined;

  const versionOf = (filePath: string) => fs.promises.stat(filePath).then(({ mtimeMs, size }) => `${mtimeMs} ${size}`, () => "");

  /** The new content of the file in the Files tab, if it changed. */
  async function reread() {
    const file = viewed;
    if (!file) return undefined;
    const version = await versionOf(file.path);
    if (version === file.version) return undefined;
    if (!version) {
      file.version = version;
      return { path: file.path, note: "This file no longer exists." };
    }
    try {
      const content = await readForViewing(file.path);
      file.version = version;
      return { path: file.path, ...content };
    } catch (error) {
      // The version stays, so the next refresh tries again.
      return { path: file.path, note: describeError(error) };
    }
  }

  /** Show a file. Paths outside the repository come only from TARS itself, such as its own logs. */
  async function view(filePath: string, line?: number): Promise<void> {
    const folder = shell.folder();
    trackRecentlyViewed(await fs.promises.realpath(filePath));
    const relative = folder && fs.existsSync(folder) ? path.relative(await fs.promises.realpath(folder), filePath) : filePath;
    const version = await versionOf(filePath);
    const content = await readForViewing(filePath);
    viewed = { path: filePath, version };
    shell.emit("view-file", {
      path: filePath, line, name: relative.startsWith("..") || path.isAbsolute(relative) ? filePath : relative,
      ...content,
    });
  }

  const resolve = (name: string) => resolveRepositoryFilePath(name, currentFolder());

  shell.handlePanel({
    changes: (scope: ChangeScope) => readChanges(currentFolder(), scope),
    diff: (scope: ChangeScope, file: ChangedFile) => readDiff(currentFolder(), scope, file),
    files: () => listRepositoryFiles(currentFolder()),
    view: (name: string) => view(resolve(name)),
    reread,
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
