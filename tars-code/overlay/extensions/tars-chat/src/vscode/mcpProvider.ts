import * as path from "path";
import * as vscode from "vscode";
import { repositoryMcpServers, repositoryMcpVersions, type McpServer } from "../mcpConfig";
import type { McpDefinitionExpectation } from "./mcpDefinitionWait";

function definitionForServer(server: McpServer): vscode.McpServerDefinition {
  if (server.kind === "http") {
    return new vscode.McpHttpServerDefinition(
      server.name, vscode.Uri.parse(server.url), server.headers, server.version,
    );
  }
  const definition = new vscode.McpStdioServerDefinition(
    server.name, server.command, server.args, server.env, server.version,
  );
  definition.cwd = vscode.Uri.file(server.cwd);
  return definition;
}

export interface McpRepositoryRootUpdate {
  changed: boolean;
  expectedDefinitions: readonly McpDefinitionExpectation[];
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

  const provider: vscode.McpServerDefinitionProvider = {
    onDidChangeMcpServerDefinitions: onDidChangeEmitter.event,
    provideMcpServerDefinitions: () => repositoryRoot
      ? repositoryMcpServers(repositoryRoot).map(definitionForServer)
      : [],
  };

  updateMcpRepositoryRoot = async (root: string): Promise<McpRepositoryRootUpdate> => {
    const resolved = path.resolve(root);
    const expectedDefinitions = repositoryMcpVersions(resolved);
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
    if (repositoryRoot) {
      const watcher = vscode.workspace.createFileSystemWatcher(
        new vscode.RelativePattern(vscode.Uri.file(repositoryRoot), ".tars/mcp.json"),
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
