import { host, type ChatSurface } from "./host";

import { backendScopeId } from "./backendSessionScope";
import { registerSelectedExecutionRoot, type RepositoryRemoteReport } from "./repositoryContext";

export interface RepositoryDirectoryControllerOptions {
  serverUrl: () => string;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  knownRepositoryRemotes: () => RepositoryRemoteReport[];
  repositoryRemote: (repositoryPath: string) => string | undefined;
  hydrateSessionRepository: (sessionId: string | undefined, repositoryPath: string | undefined) => void;
  registerBackendRepository: (backendRepositoryId: string | undefined, repositoryPath: string | undefined) => void;
  initPanel: (webview: ChatSurface) => Promise<void>;
  tarsDiagLine: (line: string) => void;
}

export interface RepositoryDirectoryController {
  reportRepositoryRemotes(webview: ChatSurface): Promise<void>;
  /** Resolves to the chosen repository's id, including one that was already added. */
  addRepository(webview: ChatSurface): Promise<string | undefined>;
  setRepositoryHidden(webview: ChatSurface, repositoryId: string, hidden: boolean): Promise<void>;
}

export function createRepositoryDirectoryController(
  opts: RepositoryDirectoryControllerOptions,
): RepositoryDirectoryController {
  async function postJson(
    webview: ChatSurface,
    route: string,
    body: unknown,
  ): Promise<Response | undefined> {
    const base = opts.serverUrl();
    const scope = backendScopeId(base);
    try {
      const response = await opts.nodeFetch(`${base}${route}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...opts.requestHeaders(webview) },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(20_000),
      });
      return scope === backendScopeId(opts.serverUrl()) ? response : undefined;
    } catch (err) {
      if (scope === backendScopeId(opts.serverUrl())) opts.tarsDiagLine(`POST ${route} failed: ${String(err)}`);
      return undefined;
    }
  }

  async function reportRepositoryRemotes(webview: ChatSurface): Promise<void> {
    const repositories = opts.knownRepositoryRemotes();
    if (repositories.length === 0) {
      return;
    }
    await postJson(webview, "/api/repositories/identities", { repositories });
  }

  async function addRepository(webview: ChatSurface): Promise<string | undefined> {
    const repositoryPath = await host().ui.selectFolder("Add Repository");
    if (!repositoryPath) return undefined;
    const scope = backendScopeId(opts.serverUrl());
    registerSelectedExecutionRoot(repositoryPath);
    const response = await postJson(webview, "/api/repositories", {
      path: repositoryPath,
      remote: opts.repositoryRemote(repositoryPath),
    });
    if (scope !== backendScopeId(opts.serverUrl())) return undefined;
    if (!response?.ok) {
      host().ui.warn(`tars-chat: could not add "${repositoryPath}".`);
      return undefined;
    }
    const added = (await response.json().catch(() => undefined)) as
      | { repository?: { id?: string } }
      | undefined;
    if (scope !== backendScopeId(opts.serverUrl())) return undefined;
    opts.registerBackendRepository(added?.repository?.id, repositoryPath);
    await opts.initPanel(webview);
    return added?.repository?.id;
  }

  async function setRepositoryHidden(
    webview: ChatSurface,
    repositoryId: string,
    hidden: boolean,
  ): Promise<void> {
    if (!repositoryId) {
      return;
    }
    const scope = backendScopeId(opts.serverUrl());
    const response = await postJson(
      webview,
      `/api/repositories/${encodeURIComponent(repositoryId)}/hidden`,
      { hidden },
    );
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (!response?.ok) {
      host().ui.warn("tars-chat: could not update the repository list.");
      return;
    }
    await opts.initPanel(webview);
  }

  return { reportRepositoryRemotes, addRepository, setRepositoryHidden };
}
