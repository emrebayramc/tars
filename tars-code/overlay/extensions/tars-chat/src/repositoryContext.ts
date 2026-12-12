import * as crypto from "crypto";
import { execFileSync } from "child_process";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import { executionEnvironment, startupExecutionPolicy } from './executionPolicy';

const REPOSITORY_CONTEXT_STORAGE_KEY = "tars.repositoryContext.v1";

interface StoredRepository {
  path: string;
  name: string;
}

interface StoredRepositoryContext {
  version: 1;
  repositories: Record<string, StoredRepository>;
  sessionRepositories: Record<string, string>;
  backendRepositories?: Record<string, string>;
}

export interface RepositoryIdentity {
  id: string;
  path: string;
  name: string;
}

export interface RepositoryRemoteReport {
  path: string;
  remote: string;
}

export interface RepositoryContextRegistry {
  defaultRepositoryPath(): string | undefined;
  ensureSessionRepository(sessionId: string): string | undefined;
  repositoryPathForSession(sessionId: string | undefined): string | undefined;
  repositoryIdentityForSession(sessionId: string | undefined): RepositoryIdentity | undefined;
  repositoryPathForId(repositoryId: string | undefined): string | undefined;
  hydrateSessionRepository(sessionId: string | undefined, repositoryPath: string | undefined): void;
  knownRepositoryRemotes(): RepositoryRemoteReport[];
  repositoryRemote(repositoryPath: string): string | undefined;
  registerBackendRepository(backendRepositoryId: string | undefined, repositoryPath: string | undefined): void;
  forgetBackendRepository(backendRepositoryId: string, sessionIds: string[]): void;
}

const operatorSelectedExecutionRoots = new Set<string>();
export function registerSelectedExecutionRoot(value: string): void {
  const canonical = existingDirectoryPath(value);
  if (canonical) operatorSelectedExecutionRoots.add(canonical);
}
export function selectedExecutionRootForSession(sessionId: string): string | undefined {
  const candidate = existingDirectoryPath(repositoryPathForSession(sessionId));
  if (!candidate) return undefined;
  const workspaceRoots = (vscode.workspace.workspaceFolders || []).map(folder => existingDirectoryPath(folder.uri.fsPath));
  return workspaceRoots.includes(candidate) || operatorSelectedExecutionRoots.has(candidate) ? candidate : undefined;
}

let activeRepositoryContext: RepositoryContextRegistry | undefined;

export function setRepositoryContextRegistry(registry: RepositoryContextRegistry): void {
  activeRepositoryContext = registry;
}

function repositoryContext(): RepositoryContextRegistry {
  if (!activeRepositoryContext) {
    throw new Error("Repository context registry is not initialized");
  }
  return activeRepositoryContext;
}

export function forgetBackendRepository(repositoryId: string, sessionIds: string[]): void {
  repositoryContext().forgetBackendRepository(repositoryId, sessionIds);
}

export function defaultRepositoryPath(): string | undefined {
  return repositoryContext().defaultRepositoryPath();
}

export function repositoryPathForSession(sessionId: string | undefined): string | undefined {
  return repositoryContext().repositoryPathForSession(sessionId);
}

export function repositoryIdentityForSession(sessionId: string | undefined): RepositoryIdentity | undefined {
  return repositoryContext().repositoryIdentityForSession(sessionId);
}

export function repositoryPathForId(repositoryId: string | undefined): string | undefined {
  return repositoryContext().repositoryPathForId(repositoryId);
}

export function ensureSessionRepository(sessionId: string): string | undefined {
  return repositoryContext().ensureSessionRepository(sessionId);
}

export function hydrateSessionRepository(sessionId: string | undefined, repositoryPath: string | undefined): void {
  repositoryContext().hydrateSessionRepository(sessionId, repositoryPath);
}

export function registerBackendRepository(
  backendRepositoryId: string | undefined,
  repositoryPath: string | undefined,
): void {
  repositoryContext().registerBackendRepository(backendRepositoryId, repositoryPath);
}

export function knownRepositoryRemotes(): RepositoryRemoteReport[] {
  return repositoryContext().knownRepositoryRemotes();
}

export function repositoryRemote(repositoryPath: string): string | undefined {
  return repositoryContext().repositoryRemote(repositoryPath);
}

function existingDirectoryPath(value: string | undefined): string | undefined {
  if (!value?.trim()) {
    return undefined;
  }
  try {
    const resolved = fs.realpathSync.native(value);
    return fs.statSync(resolved).isDirectory() ? resolved : undefined;
  } catch {
    return undefined;
  }
}

function gitRepositoryRoot(repositoryPath: string): string | undefined {
  try {
    const root = execFileSync(startupExecutionPolicy.configured ? '/usr/bin/git' : "git", ["-C", repositoryPath, "rev-parse", "--show-toplevel"], {
      ...(startupExecutionPolicy.configured ? { env: { ...executionEnvironment } } : {}),
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 1000,
    }).trim();
    return existingDirectoryPath(root);
  } catch {
    return undefined;
  }
}

const repositoryRootCache = new Map<string, string>();

function canonicalRepositoryPath(value: string | undefined): string | undefined {
  const resolved = existingDirectoryPath(value);
  if (!resolved) {
    return undefined;
  }
  // In opted-in execution, repository config/discovery cannot widen the actual
  // operator-selected root (core.worktree and gitdir pointers are not authority).
  if (startupExecutionPolicy.configured) return resolved;
  const cached = repositoryRootCache.get(resolved);
  if (cached) {
    return cached;
  }
  const canonicalPath = gitRepositoryRoot(resolved) ?? resolved;
  repositoryRootCache.set(resolved, canonicalPath);
  return canonicalPath;
}

function gitRemoteUrl(repositoryPath: string): string | undefined {
  try {
    const remote = execFileSync(startupExecutionPolicy.configured ? '/usr/bin/git' : "git", ["-C", repositoryPath, "remote", "get-url", "origin"], {
      ...(startupExecutionPolicy.configured ? { env: { ...executionEnvironment } } : {}),
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 2000,
    }).trim();
    return remote || undefined;
  } catch {
    return undefined;
  }
}

function repositoryId(repositoryPath: string): string {
  const stablePath = repositoryPath.replace(/\\/g, "/");
  return `repo_${crypto.createHash("sha256").update(stablePath).digest("hex").slice(0, 24)}`;
}

function emptyStoredContext(): StoredRepositoryContext {
  return { version: 1, repositories: {}, sessionRepositories: {}, backendRepositories: {} };
}

export function createRepositoryContextRegistry(
  globalState: vscode.Memento,
  resolveDefaultRepositoryPath: () => string | undefined,
): RepositoryContextRegistry {
  const stored = globalState.get<StoredRepositoryContext>(REPOSITORY_CONTEXT_STORAGE_KEY);
  const state = stored?.version === 1 ? stored : emptyStoredContext();
  if (!state.backendRepositories) {
    state.backendRepositories = {};
  }

  const persist = (): void => {
    void globalState.update(REPOSITORY_CONTEXT_STORAGE_KEY, state);
  };

  const mergedCanonicalPaths = new Set<string>();

  const registerRepository = (candidate: string | undefined): string | undefined => {
    const canonicalPath = canonicalRepositoryPath(candidate);
    if (!canonicalPath) {
      return undefined;
    }
    const id = repositoryId(canonicalPath);
    const name = path.basename(canonicalPath) || canonicalPath;
    const existing = state.repositories[id];
    let changed = false;
    if (existing?.path !== canonicalPath || existing.name !== name) {
      state.repositories[id] = { path: canonicalPath, name };
      changed = true;
    }
    if (!mergedCanonicalPaths.has(canonicalPath)) {
      mergedCanonicalPaths.add(canonicalPath);
      for (const [existingId, repository] of Object.entries(state.repositories)) {
        if (existingId === id || canonicalRepositoryPath(repository.path) !== canonicalPath) {
          continue;
        }
        for (const [sessionId, sessionRepositoryId] of Object.entries(state.sessionRepositories)) {
          if (sessionRepositoryId === existingId) {
            state.sessionRepositories[sessionId] = id;
          }
        }
        delete state.repositories[existingId];
        changed = true;
      }
    }
    if (changed) {
      persist();
    }
    return id;
  };

  const registerBackendRepository = (
    backendRepositoryId: string | undefined,
    candidate: string | undefined,
  ): void => {
    if (!backendRepositoryId) {
      return;
    }
    const canonicalPath = canonicalRepositoryPath(candidate);
    if (!canonicalPath) {
      return;
    }
    registerRepository(canonicalPath);
    if (state.backendRepositories![backendRepositoryId] === canonicalPath) {
      return;
    }
    state.backendRepositories![backendRepositoryId] = canonicalPath;
    persist();
  };

  const forgetBackendRepository = (backendRepositoryId: string, sessionIds: string[]): void => {
    const repositoryPath = state.backendRepositories![backendRepositoryId];
    delete state.backendRepositories![backendRepositoryId];
    for (const sessionId of sessionIds) delete state.sessionRepositories[sessionId];
    if (repositoryPath) {
      const localId = repositoryId(repositoryPath);
      const stillReferenced = Object.values(state.sessionRepositories).includes(localId)
        || Object.values(state.backendRepositories!).includes(repositoryPath);
      if (!stillReferenced) delete state.repositories[localId];
    }
    persist();
  };

  const repositoryIdentityForId = (id: string | undefined): RepositoryIdentity | undefined => {
    if (!id) {
      return undefined;
    }
    const canonicalId = registerRepository(
      state.repositories[id]?.path ?? state.backendRepositories![id],
    );
    if (!canonicalId) {
      return undefined;
    }
    const repository = state.repositories[canonicalId];
    if (!repository) {
      return undefined;
    }
    return {
      id: canonicalId,
      path: repository.path,
      name: repository.name || path.basename(repository.path) || repository.path,
    };
  };

  const repositoryIdentityForSession = (sessionId: string | undefined): RepositoryIdentity | undefined => {
    if (!sessionId) {
      return undefined;
    }
    return repositoryIdentityForId(state.sessionRepositories[sessionId]);
  };

  const repositoryPathForSession = (sessionId: string | undefined): string | undefined => {
    return repositoryIdentityForSession(sessionId)?.path;
  };

  const hydrateSessionRepository = (sessionId: string | undefined, candidate: string | undefined): void => {
    if (!sessionId) {
      return;
    }
    const id = registerRepository(candidate);
    if (!id || state.sessionRepositories[sessionId] === id) {
      return;
    }
    state.sessionRepositories[sessionId] = id;
    persist();
  };

  const defaultRepositoryPath = (): string | undefined => {
    const id = registerRepository(resolveDefaultRepositoryPath());
    return id ? canonicalRepositoryPath(state.repositories[id]?.path) : undefined;
  };

  const ensureSessionRepository = (sessionId: string): string | undefined => {
    const existing = repositoryPathForSession(sessionId);
    if (existing) {
      return existing;
    }
    const fallback = defaultRepositoryPath();
    if (fallback) {
      hydrateSessionRepository(sessionId, fallback);
    }
    return fallback;
  };

  const remoteCache = new Map<string, string | undefined>();

  const repositoryRemote = (repositoryPath: string): string | undefined => {
    const canonicalPath = canonicalRepositoryPath(repositoryPath);
    if (!canonicalPath) {
      return undefined;
    }
    if (!remoteCache.has(canonicalPath)) {
      remoteCache.set(canonicalPath, gitRemoteUrl(canonicalPath));
    }
    return remoteCache.get(canonicalPath);
  };

  const knownRepositoryRemotes = (): RepositoryRemoteReport[] => {
    const reports: RepositoryRemoteReport[] = [];
    for (const repository of Object.values(state.repositories)) {
      const remote = repositoryRemote(repository.path);
      if (remote) {
        reports.push({ path: repository.path, remote });
      }
    }
    return reports;
  };

  return {
    defaultRepositoryPath,
    ensureSessionRepository,
    repositoryPathForSession,
    repositoryIdentityForSession,
    repositoryPathForId: (repositoryId) => repositoryIdentityForId(repositoryId)?.path,
    hydrateSessionRepository,
    knownRepositoryRemotes,
    repositoryRemote,
    registerBackendRepository,
    forgetBackendRepository,
  };
}
