import * as vscode from "vscode";

import { backendScopeId } from "./backendSessionScope";
import { registerSelectedExecutionRoot, type RepositoryRemoteReport } from "./repositoryContext";

export interface RepositoryDirectoryControllerOptions {
  serverUrl: () => string;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: vscode.Webview) => Record<string, string>;
  knownRepositoryRemotes: () => RepositoryRemoteReport[];
  repositoryRemote: (repositoryPath: string) => string | undefined;
  hydrateSessionRepository: (sessionId: string | undefined, repositoryPath: string | undefined) => void;
  registerBackendRepository: (backendRepositoryId: string | undefined, repositoryPath: string | undefined) => void;
  initPanel: (webview: vscode.Webview) => Promise<void>;
  tarsDiagLine: (line: string) => void;
}

export interface RepositoryDirectoryController {
  reportRepositoryRemotes(webview: vscode.Webview): Promise<void>;
  addRepository(webview: vscode.Webview): Promise<void>;
  setRepositoryHidden(webview: vscode.Webview, repositoryId: string, hidden: boolean): Promise<void>;
}

export function createRepositoryDirectoryController(
  opts: RepositoryDirectoryControllerOptions,
): RepositoryDirectoryController {
  async function postJson(
    webview: vscode.Webview,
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

  async function reportRepositoryRemotes(webview: vscode.Webview): Promise<void> {
    const repositories = opts.knownRepositoryRemotes();
    if (repositories.length === 0) {
      return;
    }
    await postJson(webview, "/api/repositories/identities", { repositories });
  }

  async function addRepository(webview: vscode.Webview): Promise<void> {
    const picked = await vscode.window.showOpenDialog({
      canSelectFiles: false,
      canSelectFolders: true,
      canSelectMany: false,
      openLabel: "Add Repository",
    });
    const repositoryPath = picked?.[0]?.fsPath;
    if (!repositoryPath) {
      return;
    }
    const scope = backendScopeId(opts.serverUrl());
    registerSelectedExecutionRoot(repositoryPath);
    const response = await postJson(webview, "/api/repositories", {
      path: repositoryPath,
      remote: opts.repositoryRemote(repositoryPath),
    });
    if (scope !== backendScopeId(opts.serverUrl())) return;
    if (!response?.ok) {
      vscode.window.showWarningMessage(`tars-chat: could not add "${repositoryPath}".`);
      return;
    }
    const added = (await response.json().catch(() => undefined)) as
      | { repository?: { id?: string } }
      | undefined;
    if (scope !== backendScopeId(opts.serverUrl())) return;
    opts.registerBackendRepository(added?.repository?.id, repositoryPath);
    await opts.initPanel(webview);
  }

  async function setRepositoryHidden(
    webview: vscode.Webview,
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
      vscode.window.showWarningMessage("tars-chat: could not update the repository list.");
      return;
    }
    await opts.initPanel(webview);
  }

  return { reportRepositoryRemotes, addRepository, setRepositoryHidden };
}
