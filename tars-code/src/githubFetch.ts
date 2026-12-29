import { execFile, execFileSync } from "child_process";

import { enrichedEnv, resolveExecutable } from "./shellEnv";

/**
 * GitHub-aware URL rewriting + auth headers for the extension's `fetch_url`
 * remote tool implementation.
 *
 * Why this exists:
 * The previous `toolFetchUrl` was just `curl -sL <URL>`. For a private GitHub
 * PR URL it returned the GitHub login HTML, the agent reported "fetch failed",
 * and the review fell back to reading the local checkout — which is wrong
 * because the local branch may differ from the PR branch.
 *
 * Mirror of `src/tars/agentic/integrations/github_fetch.py` so server-side and remote-side
 * `fetch_url` behave identically. Failure mode is explicit: when the URL is a
 * GitHub URL and no token is available, we send no Authorization header and
 * let the HTTP layer fail with 401/404 — we do NOT silently degrade.
 */

const PR_URL_RE =
  /^https?:\/\/(?:www\.)?github\.com\/([^/]+)\/([^/]+)\/pull\/(\d+)\/?(?:\?.*)?$/;

const GITHUB_HOSTS = new Set([
  "github.com",
  "www.github.com",
  "api.github.com",
  "raw.githubusercontent.com",
]);

export function isGithubHost(url: string): boolean {
  try {
    return GITHUB_HOSTS.has(new URL(url).hostname);
  } catch {
    return false;
  }
}

export function pullRequestDiffUrl(url: string): string | null {
  const m = url.match(PR_URL_RE);
  if (!m) {
    return null;
  }
  return `https://api.github.com/repos/${m[1]}/${m[2]}/pulls/${m[3]}`;
}

let _cachedGhToken: string | null | undefined = undefined;

/**
 * Discovery ladder (deterministic, not a behavior fallback):
 *   1. `GH_TOKEN` env var.
 *   2. `gh auth token` from the local gh CLI.
 *   3. null.
 * The result is cached for the lifetime of the extension host process so we
 * don't fork `gh` on every fetch.
 */
function discoverGhToken(): string | null {
  if (_cachedGhToken !== undefined) {
    return _cachedGhToken;
  }
  const fromEnv = process.env.GH_TOKEN;
  if (fromEnv) {
    _cachedGhToken = fromEnv;
    return fromEnv;
  }
  let out = "";
  try {
    out = execFileSync("gh", ["auth", "token"], {
      encoding: "utf-8",
      timeout: 5000,
      windowsHide: true,
      stdio: ["ignore", "pipe", "ignore"],
    }).trim();
  } catch (err: any) {
    // ENOENT = gh not installed. Treat that as "no token available" (normal
    // for users who haven't installed gh). Anything else (gh exists but
    // `auth token` failed — e.g. not logged in) is also "no token available";
    // we want the downstream HTTP call to fail loud with 401/404 on private
    // repos rather than ever falling back to an unauthenticated GitHub fetch
    // and getting back the login HTML page.
    out = "";
  }
  _cachedGhToken = out || null;
  return _cachedGhToken;
}

export interface GithubRequest {
  url: string;
  headers: Record<string, string>;
}

export interface ActivePullRequest {
  number: number;
  url: string;
}

export const OPEN_PULL_REQUEST_LIMIT = 100;

/** Open pull requests, most recently updated first; at most OPEN_PULL_REQUEST_LIMIT. */
export async function listOpenPullRequests(repositoryPath: string): Promise<ActivePullRequest[]> {
  const gh = resolveExecutable("gh");
  if (!gh) {
    throw new Error("GitHub CLI is not installed or is not available on PATH.");
  }
  const output = await new Promise<string>((resolve, reject) => {
    execFile(
      gh,
      [
        "pr",
        "list",
        "--state",
        "open",
        "--limit",
        String(OPEN_PULL_REQUEST_LIMIT),
        "--json",
        "number,url,updatedAt",
      ],
      {
        cwd: repositoryPath,
        encoding: "utf-8",
        env: enrichedEnv(),
        timeout: 15_000,
        windowsHide: true,
        maxBuffer: 1024 * 1024,
      },
      (error, stdout, stderr) => {
        if (error) {
          reject(new Error(stderr.trim() || error.message));
          return;
        }
        resolve(stdout);
      },
    );
  });
  const parsed = JSON.parse(output) as Array<{ number?: number; url?: string; updatedAt?: string }>;
  if (!Array.isArray(parsed)) {
    throw new Error("GitHub CLI returned an invalid pull request list.");
  }
  return parsed
    .map(item => {
      if (!Number.isInteger(item.number) || typeof item.url !== "string" || !item.url) {
        throw new Error("GitHub CLI returned an invalid pull request.");
      }
      return {
        number: item.number as number,
        url: item.url,
        updatedAt: typeof item.updatedAt === "string" ? item.updatedAt : "",
      };
    })
    .sort((left, right) => right.updatedAt.localeCompare(left.updatedAt))
    .map(({ number, url }) => ({ number, url }));
}

export async function listActivePullRequests(repositoryPath: string): Promise<ActivePullRequest[]> {
  return (await listOpenPullRequests(repositoryPath)).slice(0, 3);
}

export function githubRequest(url: string): GithubRequest {
  const headers: Record<string, string> = { "User-Agent": "TARS/1.0" };
  if (!isGithubHost(url)) {
    return { url, headers };
  }

  const prApi = pullRequestDiffUrl(url);
  let finalUrl: string;
  if (prApi !== null) {
    finalUrl = prApi;
    headers["Accept"] = "application/vnd.github.v3.diff";
  } else {
    finalUrl = url;
    headers["Accept"] = "application/vnd.github+json";
  }

  const token = discoverGhToken();
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
    headers["X-GitHub-Api-Version"] = "2022-11-28";
  }
  return { url: finalUrl, headers };
}

/** Test-only hook to reset the cached token between tests. */
export function _resetTokenCacheForTest(): void {
  _cachedGhToken = undefined;
}
