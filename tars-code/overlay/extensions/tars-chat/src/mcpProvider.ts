import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";
import type { McpDefinitionExpectation } from "./mcpDefinitionWait";

interface TarsMcpServerConfig {
  transport?: string;
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  cwd?: string;
  url?: string;
  headers?: Record<string, string>;
}

interface TarsMcpConfig {
  mcpServers?: Record<string, TarsMcpServerConfig>;
  servers?: Record<string, TarsMcpServerConfig>;
}

function repositoryMcpConfigPaths(repositoryPath: string): string[] {
  return [path.join(repositoryPath, ".tars", "mcp.json")];
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string")
    ? value
    : [];
}

function asStringMap(value: unknown): Record<string, string> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return {};
  }
  const out: Record<string, string> = {};
  for (const [key, raw] of Object.entries(value)) {
    if (typeof raw === "string") {
      out[key] = raw;
    }
  }
  return out;
}

const HEADER_FILE_REFERENCE_RE = /\$\{file:([^}]+)\}/g;

function resolveHeaderFilePath(folder: vscode.WorkspaceFolder, rawPath: string): string {
  const trimmed = rawPath.trim();
  const homeRelative = trimmed.startsWith("~/");
  if (homeRelative) {
    return path.join(os.homedir(), trimmed.slice(2));
  }
  const absolute = path.isAbsolute(trimmed);
  if (absolute) {
    return trimmed;
  }
  return path.resolve(folder.uri.fsPath, trimmed);
}

function expandHeaderValue(folder: vscode.WorkspaceFolder, value: string): string {
  return value.replace(HEADER_FILE_REFERENCE_RE, (_match, rawPath: string) => {
    const filePath = resolveHeaderFilePath(folder, rawPath);
    return fs.readFileSync(filePath, "utf-8").trim();
  });
}

function headersForServer(folder: vscode.WorkspaceFolder, value: unknown): Record<string, string> {
  const headers = asStringMap(value);
  const out: Record<string, string> = {};
  for (const [key, raw] of Object.entries(headers)) {
    out[key] = expandHeaderValue(folder, raw);
  }
  return out;
}

function readConfig(filePath: string): TarsMcpConfig {
  if (!fs.existsSync(filePath)) {
    return {};
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf-8"));
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function definitionForServer(
  folder: vscode.WorkspaceFolder,
  name: string,
  server: TarsMcpServerConfig,
): vscode.McpServerDefinition | undefined {
  const version = JSON.stringify(server);
  if (server.url) {
    return new vscode.McpHttpServerDefinition(
      name,
      vscode.Uri.parse(server.url),
      headersForServer(folder, server.headers),
      version,
    );
  }

  const command = (server.command || "").trim();
  if (!command) {
    return undefined;
  }
  const definition = new vscode.McpStdioServerDefinition(
    name,
    command,
    asStringArray(server.args),
    asStringMap(server.env),
    version,
  );
  const cwd = (server.cwd || "").trim();
  definition.cwd = vscode.Uri.file(cwd ? path.resolve(folder.uri.fsPath, cwd) : folder.uri.fsPath);
  return definition;
}

export interface McpRepositoryRootUpdate {
  changed: boolean;
  expectedDefinitions: readonly McpDefinitionExpectation[];
}

export function repositoryMcpDefinitionExpectations(root: string): readonly McpDefinitionExpectation[] {
  const config = readConfig(path.join(root, ".tars", "mcp.json"));
  const servers = config.servers || config.mcpServers || {};
  return Object.entries(servers).map(([label, server]) => ({ label, version: JSON.stringify(server) }));
}

let updateMcpRepositoryRoot = (_root: string): Promise<McpRepositoryRootUpdate> => Promise.resolve({
  changed: false,
  expectedDefinitions: [],
});

export function setMcpRepositoryRoot(root: string): Promise<McpRepositoryRootUpdate> {
  return updateMcpRepositoryRoot(root);
}

export function registerRepositoryMcpProvider(context: vscode.ExtensionContext): void {
  const onDidChangeEmitter = new vscode.EventEmitter<void>();
  let repositoryRoot: string | undefined;
  context.subscriptions.push(onDidChangeEmitter);

  const repositoryRoots = (): string[] => repositoryRoot ? [repositoryRoot] : [];

  const provider: vscode.McpServerDefinitionProvider = {
    onDidChangeMcpServerDefinitions: onDidChangeEmitter.event,
    provideMcpServerDefinitions() {
      const definitions: vscode.McpServerDefinition[] = [];
      const seenNames = new Set<string>();
      for (const repositoryPath of repositoryRoots()) {
        for (const configPath of repositoryMcpConfigPaths(repositoryPath)) {
          const config = readConfig(configPath);
          const servers = config.servers || config.mcpServers || {};
          const folder = { uri: vscode.Uri.file(repositoryPath) } as vscode.WorkspaceFolder;
          for (const [name, server] of Object.entries(servers)) {
            if (seenNames.has(name)) {
              continue;
            }
            const definition = definitionForServer(folder, name, server);
            if (definition) {
              seenNames.add(name);
              definitions.push(definition);
            }
          }
        }
      }
      return definitions;
    },
  };

  updateMcpRepositoryRoot = async (root: string): Promise<McpRepositoryRootUpdate> => {
    const resolved = path.resolve(root);
    const expectedDefinitions = repositoryMcpDefinitionExpectations(resolved);
    if (repositoryRoot === resolved) {
      return { changed: false, expectedDefinitions };
    }
    repositoryRoot = resolved;
    resetWatchers();
    return { changed: true, expectedDefinitions };
  };

  context.subscriptions.push(
    vscode.lm.registerMcpServerDefinitionProvider("tars.repositoryMcp", provider),
  );

  const watchers: vscode.FileSystemWatcher[] = [];
  function resetWatchers() {
    for (const watcher of watchers.splice(0)) {
      watcher.dispose();
    }
    for (const repositoryPath of repositoryRoots()) {
      const watcher = vscode.workspace.createFileSystemWatcher(
        new vscode.RelativePattern(vscode.Uri.file(repositoryPath), ".tars/mcp.json"),
      );
      watcher.onDidCreate(() => onDidChangeEmitter.fire(), undefined, context.subscriptions);
      watcher.onDidChange(() => onDidChangeEmitter.fire(), undefined, context.subscriptions);
      watcher.onDidDelete(() => onDidChangeEmitter.fire(), undefined, context.subscriptions);
      watchers.push(watcher);
      context.subscriptions.push(watcher);
    }
    onDidChangeEmitter.fire();
  }

  resetWatchers();
}
