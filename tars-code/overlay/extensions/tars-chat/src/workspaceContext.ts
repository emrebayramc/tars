import * as fs from "fs";
import * as path from "path";
import { host } from "./host";
import { readProjectContextSnapshot } from "./projectContextSnapshot";
import { readWorkspaceGuidanceSnapshot } from "./workspaceGuidanceSnapshot";

const WORKSPACE_CONTEXT_TARS_FILES = [".tars/REMINDERS.md"];
const WORKSPACE_CONTEXT_MAX_FILE_BYTES = 64 * 1024;
const WORKSPACE_CONTEXT_MAX_PAYLOAD_BYTES = 512 * 1024;

const FILE_TREE_IGNORE_DIRS = new Set([
  "node_modules", "__pycache__", ".git", "venv", ".venv", "dist", "build",
  ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "target", ".next", ".nuxt",
]);
const FILE_TREE_MAX_DEPTH = 4;
const FILE_TREE_MAX_FILES_PER_DIR = 20;
const FILE_TREE_MAX_DIRS_PER_DIR = 15;
const FILE_TREE_MAX_BYTES = 10 * 1024;

const RECENTLY_VIEWED_MAX = 15;
const recentlyViewedFiles: string[] = [];

function gatherFileTree(wsDir: string): string {
  if (!wsDir || !fs.existsSync(wsDir)) {
    return "";
  }
  const lines: string[] = [];

  function walk(dir: string, depth: number, prefix: string): void {
    if (depth > FILE_TREE_MAX_DEPTH) {
      return;
    }
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    const dirs = entries
      .filter(e => e.isDirectory() && !e.name.startsWith(".") && !FILE_TREE_IGNORE_DIRS.has(e.name))
      .sort((a, b) => a.name.localeCompare(b.name));
    const files = entries
      .filter(e => e.isFile() && !e.name.startsWith("."))
      .sort((a, b) => a.name.localeCompare(b.name));

    const shownFiles = files.slice(0, FILE_TREE_MAX_FILES_PER_DIR);
    for (const f of shownFiles) {
      lines.push(`${prefix}${f.name}`);
    }
    if (files.length > FILE_TREE_MAX_FILES_PER_DIR) {
      lines.push(`${prefix}... (${files.length - FILE_TREE_MAX_FILES_PER_DIR} more files)`);
    }
    const shownDirs = dirs.slice(0, FILE_TREE_MAX_DIRS_PER_DIR);
    for (const d of shownDirs) {
      lines.push(`${prefix}${d.name}/`);
      walk(path.join(dir, d.name), depth + 1, prefix + "  ");
    }
    if (dirs.length > FILE_TREE_MAX_DIRS_PER_DIR) {
      lines.push(`${prefix}... (${dirs.length - FILE_TREE_MAX_DIRS_PER_DIR} more dirs)`);
    }
  }

  walk(wsDir, 0, "");
  const result = lines.join("\n");
  return result.slice(0, FILE_TREE_MAX_BYTES);
}

function readWorkspaceFile(absPath: string, log?: (line: string) => void): string | undefined {
  try {
    if (!fs.existsSync(absPath) || !fs.statSync(absPath).isFile()) {
      return undefined;
    }
    const buf = fs.readFileSync(absPath);
    return buf.slice(0, WORKSPACE_CONTEXT_MAX_FILE_BYTES).toString("utf8");
  } catch (err) {
    log?.(`workspace_context: failed reading ${absPath}: ${err}`);
    return undefined;
  }
}

function listTarsSkillFiles(wsDir: string): string[] {
  const dir = path.join(wsDir, ".tars", "skills");
  if (!fs.existsSync(dir) || !fs.statSync(dir).isDirectory()) {
    return [];
  }

  const out: string[] = [];
  const stack = [dir];

  const isSkillFile = (fullPath: string, entryName: string): boolean => {
    if (!entryName.endsWith(".md")) {
      return false;
    }
    const rel = path.relative(dir, fullPath).split(path.sep).join("/");
    if (!rel || rel.startsWith("..")) {
      return false;
    }
    if (!rel.includes("/")) {
      return true;
    }
    return entryName.toLowerCase() === "skill.md";
  };

  while (stack.length) {
    const current = stack.pop()!;
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(current, { withFileTypes: true });
    } catch {
      continue;
    }

    for (const entry of entries) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) {
        stack.push(full);
        continue;
      }
      if (entry.isFile() && isSkillFile(full, entry.name)) {
        out.push(full);
      }
    }
  }

  return out.sort();
}

export function gatherLocalProjectSkills(wsDir: string): string {
  if (!wsDir) {
    return "";
  }
  const files: Record<string, string> = {};
  let total = 0;
  for (const abs of listTarsSkillFiles(wsDir)) {
    const rel = path.relative(wsDir, abs).split(path.sep).join("/");
    const content = readWorkspaceFile(abs);
    if (!content || !content.trim()) {
      continue;
    }
    if (total + content.length > WORKSPACE_CONTEXT_MAX_PAYLOAD_BYTES) {
      break;
    }
    files[rel] = content;
    total += content.length;
  }
  if (Object.keys(files).length === 0) {
    return "";
  }
  return JSON.stringify(files);
}

export function gatherWorkspaceContext(wsDir: string, log?: (line: string) => void): string {
  if (!wsDir) {
    return "";
  }
  const files = readWorkspaceGuidanceSnapshot(wsDir, WORKSPACE_CONTEXT_MAX_PAYLOAD_BYTES, log);
  let total = Object.values(files).reduce((sum, text) => sum + Buffer.byteLength(text, "utf8"), 0);
  const add = (relPath: string, content: string | undefined): void => {
    if (!content || !content.trim()) {
      return;
    }
    const bytes = Buffer.byteLength(content, "utf8");
    if (total + bytes > WORKSPACE_CONTEXT_MAX_PAYLOAD_BYTES) {
      return;
    }
    files[relPath] = content;
    total += bytes;
  };
  for (const rel of WORKSPACE_CONTEXT_TARS_FILES) {
    add(rel, readWorkspaceFile(path.join(wsDir, rel), log));
  }
  const snapshot = readProjectContextSnapshot(
    wsDir, WORKSPACE_CONTEXT_MAX_PAYLOAD_BYTES - total, log,
  );
  for (const [key, content] of Object.entries(snapshot)) {
    files[key] = content;
    total += Buffer.byteLength(content, "utf8");
  }
  const tree = gatherFileTree(wsDir);
  if (tree) {
    add("__file_tree__", tree);
  }
  if (Object.keys(files).length === 0) {
    return "";
  }
  return JSON.stringify(files);
}

function relativize(fsPath: string, wsFolder: string | undefined): string {
  if (wsFolder && fsPath.startsWith(wsFolder)) {
    return fsPath.slice(wsFolder.length + 1);
  }
  return fsPath;
}

export function trackRecentlyViewed(fsPath: string, wsFolder: string | undefined): void {
  let rel = fsPath;
  if (wsFolder && rel.startsWith(wsFolder)) {
    rel = rel.slice(wsFolder.length + 1);
  }
  const idx = recentlyViewedFiles.indexOf(rel);
  if (idx !== -1) {
    recentlyViewedFiles.splice(idx, 1);
  }
  recentlyViewedFiles.unshift(rel);
  if (recentlyViewedFiles.length > RECENTLY_VIEWED_MAX) {
    recentlyViewedFiles.length = RECENTLY_VIEWED_MAX;
  }
}

export function collectIdeContext(wsFolder: string | undefined): string | undefined {
  const ctx: Record<string, unknown> = {};

  const editor = host().workspace.snapshot();
  const active = editor.activeFile;
  if (active) {
    const sel = active.selection;
    const activeFile: Record<string, unknown> = {
      path: relativize(active.path, wsFolder),
      language: active.languageId,
      line_count: active.lineCount,
      visible_range: active.visibleLines,
      cursor_line: active.cursorLine,
    };

    if (sel) {
      const selectedText = sel.text;
      if (selectedText.length > 0 && selectedText.length <= 2000) {
        activeFile.selected_text = selectedText;
        activeFile.selection_range = {
          start_line: sel.startLine,
          end_line: sel.endLine,
        };
      } else if (selectedText.length > 2000) {
        activeFile.selection_range = {
          start_line: sel.startLine,
          end_line: sel.endLine,
        };
        activeFile.selected_text_truncated = `${selectedText.slice(0, 2000)}... (${selectedText.length} chars total)`;
      }
    }

    ctx.active_file = activeFile;
  }

  const openFiles: string[] = [];
  for (const file of editor.openFiles) {
    const fp = relativize(file, wsFolder);
    if (!openFiles.includes(fp)) {
      openFiles.push(fp);
    }
  }
  if (openFiles.length > 0) {
    ctx.open_files = openFiles.slice(0, 20);
  }

  if (recentlyViewedFiles.length > 0) {
    ctx.recently_viewed_files = [...recentlyViewedFiles];
  }

  const diagnostics = editor.diagnostics.slice(0, 30).map(item => ({
    path: relativize(item.path, wsFolder),
    severity: item.severity,
    message: item.message.slice(0, 200),
    line: item.line,
  }));
  if (diagnostics.length > 0) {
    ctx.diagnostics = diagnostics;
  }

  if (editor.terminals.length > 0) {
    ctx.terminals = editor.terminals;
  }

  if (Object.keys(ctx).length === 0) {
    return undefined;
  }
  return JSON.stringify(ctx);
}
