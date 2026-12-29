import { execFile } from "child_process";
import * as fs from "fs";
import * as path from "path";
import { promisify } from "util";

import { enrichedEnv } from "./shellEnv";

/**
 * What TARS writes into a project for itself. The rest of `.tars` is the user's:
 * rules, skills and other settings that they may commit, and media that they asked for.
 */
const WORKING_FILES = [
  ".tars_memory/",
  ...["browser-connections/", "browser-profile/", "browser-screenshots/", "codebase_index/", "context.json", "metrics.json",
    "operations/", "shell-output/", "tmp/", "tool-results/"].map(name => `.tars/${name}`),
].map(name => `**/${name}`);

/** Keeps TARS's working files out of the project's commits, without changing a file that the project shares. */
export async function ignoreWorkingFiles(folder: string): Promise<void> {
  let excludeFile: string;
  try {
    const { stdout } = await promisify(execFile)("git", ["rev-parse", "--git-path", "info/exclude"], { cwd: folder, env: enrichedEnv(), windowsHide: true });
    excludeFile = path.resolve(folder, stdout.trim());
  } catch (error) {
    // Git exits with a number when the folder is not in a repository.
    if (typeof (error as { code?: unknown }).code === "number") return;
    throw error;
  }
  const current = fs.existsSync(excludeFile) ? await fs.promises.readFile(excludeFile, "utf8") : "";
  const lines = new Set(current.split(/\r?\n/));
  const missing = WORKING_FILES.filter(name => !lines.has(name));
  if (!missing.length) return;
  await fs.promises.mkdir(path.dirname(excludeFile), { recursive: true });
  const start = current && !current.endsWith("\n") ? "\n" : "";
  await fs.promises.appendFile(excludeFile, `${start}# TARS's own working files\n${missing.join("\n")}\n`);
}
