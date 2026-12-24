import { listOpenPullRequests, OPEN_PULL_REQUEST_LIMIT } from "../../overlay/extensions/tars-chat/src/githubFetch";
import type { ChatSurface } from "../../overlay/extensions/tars-chat/src/host";

const REFRESH_MS = 5 * 60_000;

export interface Repository {
  id: string;
  name: string;
  path: string;
}

/** Shows how many pull requests are open in each repository, using the GitHub CLI. */
export function createPullRequestCounts(sidebar: ChatSurface, log: (line: string) => void) {
  const counts: Record<string, string> = {};
  const checkedAt = new Map<string, number>();
  let checking = Promise.resolve();

  async function check({ id, path }: Repository): Promise<void> {
    try {
      const { length } = await listOpenPullRequests(path);
      counts[id] = length < OPEN_PULL_REQUEST_LIMIT ? String(length || "") : `${length - 1}+`;
      void sidebar.postMessage({ type: "repositoryPullRequestCounts", counts });
    } catch (error) {
      log(`pull request count failed for ${path}: ${String(error)}`);
    }
  }

  return {
    refresh(repositories: Repository[]): void {
      for (const repository of repositories) {
        if (Date.now() - (checkedAt.get(repository.id) ?? 0) < REFRESH_MS) continue;
        checkedAt.set(repository.id, Date.now());
        checking = checking.then(() => check(repository));
      }
    },
  };
}
