import { execFile } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import { promisify } from "node:util";

import { enrichedEnv } from "../shellEnv";

const run = promisify(execFile);
const MAX_DIFF_BYTES = 4 * 1024 * 1024;
/** What Git compares a repository without commits to. */
const EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904";

/** "work" is what is not committed yet; "branch" adds the commits that are not on the default branch. */
export type ChangeScope = "work" | "branch";

export interface ChangedFile {
  path: string;
  state: "added" | "modified" | "deleted" | "untracked";
  added?: number;
  deleted?: number;
}

export interface Changes {
  /** The branch that "branch" compares to, if there is one. */
  against?: string;
  files: ChangedFile[];
}

async function git(folder: string, ...args: string[]): Promise<string> {
  // Without optional locks this never gets in the way of Git commands TARS runs.
  try {
    const { stdout } = await run("git", ["--no-optional-locks", "--literal-pathspecs", ...args], {
      cwd: folder, env: enrichedEnv(), maxBuffer: MAX_DIFF_BYTES, windowsHide: true,
    });
    return stdout;
  } catch (error) {
    if ((error as { code?: unknown }).code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") throw new Error("This is too large to show here.");
    if ((error as { code?: unknown }).code === "ENOENT" && fs.existsSync(folder)) {
      throw new Error("TARS needs Git to show changes. Install it from git-scm.com, then restart TARS.");
    }
    throw error;
  }
}

/** Resolves a revision, or undefined when the repository does not have it. */
async function revision(folder: string, ...args: string[]): Promise<string | undefined> {
  try {
    return (await git(folder, ...args)).trim() || undefined;
  } catch (error) {
    if (typeof (error as { code?: unknown }).code === "number") return undefined;
    throw error;
  }
}

async function defaultBranch(folder: string): Promise<string | undefined> {
  const remote = await revision(folder, "symbolic-ref", "--short", "--quiet", "refs/remotes/origin/HEAD");
  if (remote) return remote;
  for (const name of ["origin/main", "origin/master", "main", "master"]) {
    if (await revision(folder, "rev-parse", "--verify", "--quiet", `${name}^{commit}`)) return name;
  }
  return undefined;
}

async function base(folder: string, scope: ChangeScope, against: string | undefined): Promise<string> {
  const shared = scope === "branch" && against ? await revision(folder, "merge-base", "HEAD", against) : undefined;
  return shared ?? await revision(folder, "rev-parse", "--verify", "--quiet", "HEAD") ?? EMPTY_TREE;
}

const STATES: Record<string, ChangedFile["state"]> = { A: "added", D: "deleted" };

/** Undefined when the folder is not in a Git repository. */
export async function readChanges(folder: string, scope: ChangeScope): Promise<Changes | undefined> {
  if (!await revision(folder, "rev-parse", "--git-dir")) return undefined;
  const against = await defaultBranch(folder);
  const from = await base(folder, scope, against);
  const [states, counts, untracked] = await Promise.all([
    git(folder, "diff", "--relative", "--no-renames", "--name-status", "-z", from, "--"),
    git(folder, "diff", "--relative", "--no-renames", "--numstat", "-z", from, "--"),
    git(folder, "ls-files", "--others", "--exclude-standard", "-z"),
  ]);
  const files = new Map<string, ChangedFile>();
  const fields = states.split("\0");
  for (let index = 0; index + 1 < fields.length; index += 2) {
    files.set(fields[index + 1], { path: fields[index + 1], state: STATES[fields[index]] ?? "modified" });
  }
  for (const entry of counts.split("\0")) {
    const [added, deleted, name] = entry.split("\t");
    const file = files.get(name);
    // Git counts no lines in binary files.
    if (file && added !== "-") Object.assign(file, { added: Number(added), deleted: Number(deleted) });
  }
  // A name that ends in a slash is another repository inside this one.
  for (const name of untracked.split("\0")) if (name && !name.endsWith("/")) files.set(name, { path: name, state: "untracked" });
  return { against, files: [...files.values()].sort((left, right) => left.path.localeCompare(right.path)) };
}

export async function readDiff(folder: string, scope: ChangeScope, file: ChangedFile): Promise<string> {
  if (file.state !== "untracked") {
    const from = await base(folder, scope, await defaultBranch(folder));
    return git(folder, "diff", "--relative", "--no-renames", "--no-color", "--no-ext-diff", from, "--", file.path);
  }
  const filePath = path.join(folder, file.path);
  // Git would follow a new link to a folder and fail.
  if ((await fs.promises.lstat(filePath)).isSymbolicLink()) return `@@ -0,0 +1 @@\n+${await fs.promises.readlink(filePath)}`;
  try {
    return await git(folder, "diff", "--no-index", "--no-color", "--no-ext-diff", "--", "/dev/null", file.path);
  } catch (error) {
    // Comparing two files exits with 1 when they differ.
    const { code, stdout } = error as { code?: unknown; stdout?: string };
    if (code === 1 && stdout) return stdout;
    throw error;
  }
}
