import * as vscode from "vscode";

import type { EditorHost, HostMcp, HostSettings, TerminalOutput } from "../host";
import { files } from "./files";
import { waitForMcpDefinitions } from "./mcpDefinitionWait";
import { registerRepositoryMcpProvider, setMcpRepositoryRoot } from "./mcpProvider";
import { createRepositoryTerminalManager } from "./repositoryTerminalManager";
import { registerRepositoryWorkspaceFolderListener } from "./repositoryWorkspaceFolders";
import { createUi } from "./ui";
import { setAvailableUpdate } from "./updateBadge";
import { triggerWorkbenchUpdateInstall } from "./workbenchUpdateFlow";
import { workspace } from "./workspace";

const configuration = () => vscode.workspace.getConfiguration("tars");

const settings: HostSettings = {
  get: <T>(name: string) => configuration().get<T>(name),
  getUser: <T>(name: string) => configuration().inspect<T>(name)?.globalValue,
  setUser: (name, value) => configuration().update(name, value, vscode.ConfigurationTarget.Global),
  onDidChange: listener => vscode.workspace.onDidChangeConfiguration(event => {
    listener(name => event.affectsConfiguration(`tars.${name}`));
  }),
};

const mcp: HostMcp = {
  setRepositoryRoot: async root => {
    const { changed, expectedDefinitions } = await setMcpRepositoryRoot(root);
    return {
      changed,
      ready: () => waitForMcpDefinitions({
        definitions: () => vscode.lm.mcpServerDefinitions,
        onDidChange: listener => vscode.lm.onDidChangeMcpServerDefinitions(listener),
      }, expectedDefinitions),
    };
  },
  startGateway: async () => {
    const gateway = await vscode.lm.startMcpGateway();
    return gateway && {
      get address() { return gateway.address.toString(); },
      dispose: () => gateway.dispose(),
    };
  },
};

function openOutput(name: string, output: TerminalOutput): void {
  const written = new vscode.EventEmitter<string>();
  const terminal = vscode.window.createTerminal({
    name,
    pty: {
      onDidWrite: written.event,
      open: () => output.opened(chunk => written.fire(chunk)),
      close: () => output.closed(),
      handleInput: () => { },
    },
    isTransient: false,
  });
  terminal.show(true);
  const closeListener = vscode.window.onDidCloseTerminal(closed => {
    if (closed !== terminal) return;
    output.closed();
    closeListener.dispose();
  });
}

/** Runs TARS inside VS Code. */
export function createVscodeHost(context: vscode.ExtensionContext): EditorHost {
  const repositoryTerminals = createRepositoryTerminalManager();
  context.subscriptions.push(
    repositoryTerminals,
    registerRepositoryWorkspaceFolderListener(context.workspaceState),
  );
  registerRepositoryMcpProvider(context);
  return {
    isLocalDesktop: !vscode.env.remoteName && vscode.env.uiKind === vscode.UIKind.Desktop,
    ui: createUi(context.extensionUri),
    settings,
    workspace,
    files,
    terminals: { openOutput, toggleRepository: repositoryTerminals.toggle },
    mcp,
    updates: { setAvailable: setAvailableUpdate, install: triggerWorkbenchUpdateInstall },
    writeClipboard: text => vscode.env.clipboard.writeText(text),
    openExternal: url => vscode.env.openExternal(vscode.Uri.parse(url)),
  };
}
