import * as fs from "fs";
import * as path from "path";
import { spawn } from "child_process";

import {
  type DiscoveredFile,
  EXCLUDE_DIRS,
  MAX_FILE_BYTES,
  isCodeLikePath,
  isExcludedByDirectorySegment,
} from "./types";

// Discovery runs on the extension-host event loop, so every step here has to
// yield. A synchronous `git ls-files` plus a stat() per tracked file froze the
// host long enough to swallow Stop and session-switch clicks.
const GIT_LS_FILES_MAX_BYTES = 32 * 1024 * 1024;
const STAT_CONCURRENCY = 64;

function normalizeRel(rel: string): string {
  return rel.replace(/\\/g, "/");
}

function fromGit(workspaceDir: string): Promise<string[] | null> {
  return new Promise((resolve) => {
    let proc: ReturnType<typeof spawn>;
    try {
      proc = spawn("git", ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], {
        cwd: workspaceDir,
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
      });
    } catch {
      resolve(null);
      return;
    }
    const chunks: Buffer[] = [];
    let total = 0;
    let overflowed = false;
    proc.stdout?.on("data", (d: Buffer) => {
      total += d.length;
      if (total > GIT_LS_FILES_MAX_BYTES) {
        overflowed = true;
        proc.kill("SIGKILL");
        return;
      }
      chunks.push(d);
    });
    proc.stderr?.resume();
    proc.on("error", () => resolve(null));
    proc.on("close", (code) => {
      if (code !== 0 || overflowed) {
        resolve(null);
        return;
      }
      const stdout = Buffer.concat(chunks).toString("utf8");
      if (!stdout) {
        resolve([]);
        return;
      }
      resolve(
        stdout
          .split("\0")
          .map((s) => s.trim())
          .filter((s) => s.length > 0)
          .map(normalizeRel),
      );
    });
  });
}

function shouldIndexRelPath(rel: string): boolean {
  if (rel.startsWith("../") || path.isAbsolute(rel)) {
    return false;
  }
  if (isExcludedByDirectorySegment(rel)) {
    return false;
  }
  const base = path.basename(rel);
  if (base.endsWith(".min.js") || base.endsWith(".min.css")) {
    return false;
  }
  return isCodeLikePath(rel);
}

async function walkFallback(workspaceDir: string): Promise<string[]> {
  const out: string[] = [];
  const stack: string[] = [workspaceDir];
  while (stack.length > 0) {
    const current = stack.pop();
    if (!current) {
      continue;
    }
    let entries: fs.Dirent[];
    try {
      entries = await fs.promises.readdir(current, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const abs = path.join(current, entry.name);
      if (entry.isDirectory()) {
        if (EXCLUDE_DIRS.has(entry.name) || (entry.name.startsWith(".") && entry.name !== ".cursor")) {
          continue;
        }
        stack.push(abs);
        continue;
      }
      if (!entry.isFile()) {
        continue;
      }
      const rel = normalizeRel(path.relative(workspaceDir, abs));
      if (!shouldIndexRelPath(rel)) {
        continue;
      }
      out.push(rel);
    }
  }
  return out;
}

export async function discoverFiles(workspaceDir: string): Promise<DiscoveredFile[]> {
  const relPaths = (await fromGit(workspaceDir)) ?? (await walkFallback(workspaceDir));
  const candidates = relPaths.filter(shouldIndexRelPath);
  const out: DiscoveredFile[] = [];
  for (let i = 0; i < candidates.length; i += STAT_CONCURRENCY) {
    const slice = candidates.slice(i, i + STAT_CONCURRENCY);
    const stats = await Promise.all(
      slice.map(async (rel) => {
        const abs = path.join(workspaceDir, rel);
        try {
          return { rel, abs, st: await fs.promises.stat(abs) };
        } catch {
          return null;
        }
      }),
    );
    for (const entry of stats) {
      if (!entry) {
        continue;
      }
      if (!entry.st.isFile() || entry.st.size === 0 || entry.st.size > MAX_FILE_BYTES) {
        continue;
      }
      out.push({ abs: entry.abs, rel: entry.rel, mtime: entry.st.mtimeMs, size: entry.st.size });
    }
  }
  return out;
}
