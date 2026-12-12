import * as fs from "fs";
import * as path from "path";

/**
 * Build a PATH that survives VS Code launched from the macOS GUI.
 *
 * `process.env.PATH` inherited by a GUI-launched extension host is the
 * minimal LaunchServices PATH (`/usr/bin:/bin:/usr/sbin:/sbin`). Tools
 * installed via Homebrew (`/opt/homebrew/bin`, `/usr/local/bin`),
 * pyenv/asdf shims (`~/.pyenv/shims`, `~/.asdf/shims`), or user-local
 * installs (`~/.local/bin`, `~/bin`) are NOT on it. That's why
 * `spawn("rg", …)` and even `spawn("bash", …)` fail with `ENOENT` for
 * many users. We prepend the well-known directories — existing PATH
 * entries are preserved (and de-duplicated).
 *
 * The env also forces git/ssh/credential helpers into NON-INTERACTIVE mode
 * (`GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=/usr/bin/false`, `SSH_ASKPASS=/usr/bin/false`,
 * `GCM_INTERACTIVE=Never`). Without this, a `git pull` against a remote whose
 * credentials expired blocks the spawned process forever waiting for a TTY
 * prompt that will never come — the entire turn then dies at the backend's
 * 75s tool-results deadline (session `RuWiBlBTLxrtk8RJJRwV27sb`, 2026-05-05).
 * Fail fast inside the tool budget instead of hanging the turn.
 *
 * Pure / deterministic / cached after first call.
 */

const COMMON_BIN_DIRS = [
  "/opt/homebrew/bin",
  "/opt/homebrew/sbin",
  "/usr/local/bin",
  "/usr/local/sbin",
  "/usr/bin",
  "/bin",
  "/usr/sbin",
  "/sbin",
];

let cachedEnv: NodeJS.ProcessEnv | null = null;

export function enrichedEnv(): NodeJS.ProcessEnv {
  if (cachedEnv !== null) {
    return cachedEnv;
  }

  const home = process.env.HOME || "";
  const homeBins = home
    ? [
        path.join(home, ".local/bin"),
        path.join(home, "bin"),
        path.join(home, ".pyenv/shims"),
        path.join(home, ".asdf/shims"),
        path.join(home, ".cargo/bin"),
      ]
    : [];

  const existing = (process.env.PATH || "").split(path.delimiter).filter(Boolean);
  const merged: string[] = [];
  const seen = new Set<string>();
  for (const dir of [...COMMON_BIN_DIRS, ...homeBins, ...existing]) {
    if (!seen.has(dir)) {
      seen.add(dir);
      merged.push(dir);
    }
  }

  cachedEnv = {
    ...process.env,
    PATH: merged.join(path.delimiter),
    GIT_TERMINAL_PROMPT: "0",
    GIT_ASKPASS: process.env.GIT_ASKPASS || "/usr/bin/false",
    SSH_ASKPASS: process.env.SSH_ASKPASS || "/usr/bin/false",
    GCM_INTERACTIVE: process.env.GCM_INTERACTIVE || "Never",
  };
  return cachedEnv;
}

/**
 * Resolve an executable name against the enriched PATH. Returns the
 * absolute path of the first match, or `null` if not found. Useful when
 * Node's `spawn` needs an absolute path (e.g., to ensure `bash` resolves
 * to `/bin/bash` even when PATH itself is broken).
 */
export function resolveExecutable(name: string): string | null {
  const env = enrichedEnv();
  const dirs = (env.PATH || "").split(path.delimiter).filter(Boolean);
  for (const dir of dirs) {
    const candidate = path.join(dir, name);
    try {
      const stat = fs.statSync(candidate);
      if (stat.isFile() && (stat.mode & 0o111) !== 0) {
        return candidate;
      }
    } catch {
      continue;
    }
  }
  return null;
}

/**
 * Absolute path to bash. POSIX guarantees `/bin/bash` on macOS and most
 * Linux distros — falling back to PATH only if the canonical location is
 * absent (e.g., NixOS, Alpine without bash).
 */
export function bashExecutable(): string {
  if (fs.existsSync("/bin/bash")) {
    return "/bin/bash";
  }
  return resolveExecutable("bash") || "bash";
}
