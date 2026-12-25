import { shell } from "electron";
import { spawn } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";

import type { HostFiles, HostSettings } from "../host";
import { enrichedEnv } from "../shellEnv";

const BOM = "\uFEFF";
/** Types the system opens. Everything else shows in the side panel, because opening a script can run it. */
const SYSTEM_TYPES = new Set([".bmp", ".tiff", ".heic", ".pdf", ".mp4", ".mov", ".webm", ".mp3", ".wav"]);

interface Edit {
  filePath: string;
  before: string;
  after: string;
  temporary: string;
  mode: number;
  written: boolean;
}

/** Keep the byte-order mark and Windows line endings that the original file uses. */
function matchFormat(original: string, content: string): string {
  let text = content.startsWith(BOM) ? content.slice(1) : content;
  if (original.includes("\r\n") && !/[^\r]\n/.test(original)) text = text.replace(/\r?\n/g, "\r\n");
  return original.startsWith(BOM) ? BOM + text : text;
}

/** Other encodings would lose characters when the file is written back. */
async function readText(filePath: string): Promise<string> {
  const content = await fs.promises.readFile(filePath);
  try {
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(content);
  } catch {
    throw new Error(`${filePath} is not UTF-8 text, so this edit would damage it. No edits applied. Use a command that keeps its encoding.`);
  }
}

let lastEdit: Promise<void> = Promise.resolve();

/** One at a time, so that sessions editing the same file cannot overwrite each other. */
function replaceContents(...edit: Parameters<typeof applyEdits>): Promise<void> {
  const applied = lastEdit.then(() => applyEdits(...edit));
  lastEdit = applied.catch(() => { }); // The caller reports this.
  return applied;
}

async function applyEdits(
  replacements: ReadonlyMap<string, string>, expectedOriginals?: ReadonlyMap<string, string>,
): Promise<void> {
  const edits: Edit[] = [];
  try {
    for (const [requestedPath, content] of replacements) {
      // Write through links instead of replacing them.
      const filePath = await fs.promises.realpath(requestedPath);
      const before = await readText(filePath);
      if (expectedOriginals?.has(requestedPath) && expectedOriginals.get(requestedPath) !== before) {
        throw new Error(`File changed while preparing the edit: ${requestedPath}. No edits applied.`);
      }
      const { mode } = await fs.promises.stat(filePath);
      const temporary = path.join(path.dirname(filePath), `.${path.basename(filePath)}.tars-${process.pid}-${edits.length}`);
      const edit = { filePath, before, after: matchFormat(before, content), temporary, mode, written: false };
      edits.push(edit);
      await fs.promises.writeFile(temporary, edit.after, { encoding: "utf8", mode });
      await fs.promises.chmod(temporary, mode);
    }
    for (const edit of edits) {
      if (await fs.promises.readFile(edit.filePath, "utf8") !== edit.before) {
        throw new Error(`File changed before applying the edit: ${edit.filePath}.`);
      }
      await fs.promises.rename(edit.temporary, edit.filePath);
      edit.written = true;
    }
  } catch (error) {
    const written = edits.filter(edit => edit.written);
    const failures: string[] = [];
    for (const edit of written) {
      try {
        if (await fs.promises.readFile(edit.filePath, "utf8") !== edit.after) {
          throw new Error("changed after the TARS edit; preserved");
        }
        await fs.promises.writeFile(edit.temporary, edit.before, { encoding: "utf8", mode: edit.mode });
        await fs.promises.rename(edit.temporary, edit.filePath);
      } catch (rollbackError) {
        failures.push(`${edit.filePath}: ${String(rollbackError)}`);
      }
    }
    if (failures.length) throw new Error(`${String(error)}\nRollback incomplete:\n${failures.join("\n")}`);
    throw written.length ? new Error(`${String(error)}\nTARS edits rolled back.`) : error;
  } finally {
    await Promise.all(edits.map(edit => fs.promises.rm(edit.temporary, { force: true })));
  }
}

export function launch(command: string, args: string[], env = process.env): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { detached: true, stdio: "ignore", env });
    child.once("error", reject);
    child.once("spawn", () => { child.unref(); resolve(); });
  });
}

/** Runs a command the user typed, which a terminal would find. */
async function launchTyped(command: string, args: string[]): Promise<void> {
  if (process.platform === "win32") {
    // Commands such as code are .cmd files, which only cmd.exe runs. It needs its own quoting.
    const line = [command, ...args].map(part => `"${part}"`).join(" ");
    const child = spawn(line, { shell: true, stdio: "ignore", windowsHide: true });
    await new Promise<void>((resolve, reject) => {
      child.once("error", reject);
      child.once("exit", code => code ? reject(new Error(`exit code ${code}`)) : resolve());
    });
    return;
  }
  // An app opened from Finder or a desktop menu has a shorter PATH than a terminal.
  await launch(command, args, { ...process.env, PATH: enrichedEnv().PATH });
}

/**
 * Text opens in the user's editor: `tars.editorCommand` in settings, such as
 * code --goto {file}:{line}, or the system's default text editor.
 */
export async function openInEditor(settings: HostSettings, filePath: string, line = 1): Promise<void> {
  await fs.promises.access(filePath);
  // Quotes keep a path with spaces together.
  const [command, ...args] = (settings.get<string>("editorCommand") ?? "").match(/"[^"]*"|\S+/g)?.map(part => part.replaceAll('"', "")) ?? [];
  if (command) {
    const values: Record<string, string> = { "{file}": filePath, "{line}": String(line) };
    try {
      await launchTyped(command, args.map(arg => arg.replace(/\{file\}|\{line\}/g, name => values[name])));
    } catch (error) {
      throw new Error(`Could not run “${command}”. Check “My editor” in Settings. ${String(error)}`);
    }
  } else if (process.platform === "darwin") {
    await launch("/usr/bin/open", ["-t", filePath]);
  } else if (process.platform === "win32") {
    await launch("notepad.exe", [filePath]);
  } else {
    shell.showItemInFolder(filePath);
  }
}

/** `view` shows a file in the side panel. */
export function createFiles(
  settings: HostSettings, scratchPath: string, view: (filePath: string, line?: number) => Promise<void>,
): HostFiles {
  // Text shown last time, such as session logs, is not needed anymore.
  fs.promises.rm(scratchPath, { recursive: true, force: true })
    .catch(error => console.error(`Could not remove ${scratchPath}: ${String(error)}`));
  return {
    showText: (filePath, { lines }) => view(filePath, lines?.start),
    showUntitled: async (content, language) => {
      await fs.promises.mkdir(scratchPath, { recursive: true });
      const filePath = path.join(scratchPath, `tars-${Date.now()}.${language === "markdown" ? "md" : "txt"}`);
      await fs.promises.writeFile(filePath, content);
      await view(filePath);
    },
    open: async (filePath, position) => {
      if (!SYSTEM_TYPES.has(path.extname(filePath).toLowerCase())) return view(filePath, position?.line);
      const problem = await shell.openPath(filePath);
      if (problem) throw new Error(problem);
    },
    revealFolder: async folderPath => shell.showItemInFolder(folderPath),
    write: async (filePath, content) => {
      await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
      await fs.promises.writeFile(filePath, content);
    },
    replaceContents,
  };
}
