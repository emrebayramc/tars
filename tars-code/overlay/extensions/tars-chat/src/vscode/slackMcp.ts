import * as vscode from "vscode";
import { waitForMcpDefinitions } from "./mcpDefinitionWait";

const providerId = "tars.slackMcp";
const connectionKey = "tars.slackMcp.enabled";
const label = "Slack (TARS)";
const version = "1";
const endpoint = vscode.Uri.parse("https://mcp.slack.com/mcp");

export function registerSlackMcp(context: vscode.ExtensionContext): void {
  const serverId = `${context.extension.id.toLowerCase()}/${label}`;
  const definitionsChanged = new vscode.EventEmitter<void>();
  let enabled = context.globalState.get(connectionKey, false);
  let connecting = false;
  const setEnabled = (value: boolean) => {
    enabled = value;
    definitionsChanged.fire();
  };

  context.subscriptions.push(
    definitionsChanged,
    vscode.lm.registerMcpServerDefinitionProvider(providerId, {
      onDidChangeMcpServerDefinitions: definitionsChanged.event,
      provideMcpServerDefinitions: () => enabled
        ? [new vscode.McpHttpServerDefinition(label, endpoint, undefined, version)]
        : [],
    }),
    vscode.commands.registerCommand("tars.connectSlack", async () => {
      if (connecting) return;
      connecting = true;
      const wasEnabled = enabled;
      try {
        if (!wasEnabled) {
          const action = await vscode.window.showInformationMessage(
            "Use a workspace-approved Slack app with PKCE enabled and the public search and channel history scopes.",
            { modal: true }, "Connect", "Slack Setup",
          );
          if (action === "Slack Setup") {
            await vscode.env.openExternal(vscode.Uri.parse("https://docs.slack.dev/ai/slack-mcp-server/"));
            return;
          }
          if (action !== "Connect") return;
          setEnabled(true);
        }
        await waitForMcpDefinitions({
          definitions: () => vscode.lm.mcpServerDefinitions,
          onDidChange: listener => vscode.lm.onDidChangeMcpServerDefinitions(listener),
        }, [{ label, version }]);
        if (!await vscode.commands.executeCommand<boolean>("workbench.mcp.connectServer", serverId)) {
          throw new Error("Slack did not finish signing in and loading its tools.");
        }
        await context.globalState.update(connectionKey, true);
        void vscode.window.showInformationMessage("Slack is connected to TARS.");
      } catch (error) {
        if (!wasEnabled && enabled) setEnabled(false);
        void vscode.window.showErrorMessage(error instanceof Error ? error.message : "Could not connect Slack.");
      } finally {
        connecting = false;
      }
    }),
    vscode.commands.registerCommand("tars.removeSlackConnection", async () => {
      if (!enabled || connecting) return;
      await vscode.commands.executeCommand("workbench.mcp.stopServer", serverId);
      await context.globalState.update(connectionKey, false);
      setEnabled(false);
      void vscode.window.showInformationMessage("Slack was removed from TARS. Revoke the app in Slack to withdraw its authorization.");
    }),
  );
}
