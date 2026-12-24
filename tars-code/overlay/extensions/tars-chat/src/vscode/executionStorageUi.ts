import * as path from "path";
import * as vscode from "vscode";
import { availableStorageBytes, prepareExecutionStorage, releaseRecoveryReserve } from "../executionStorage";

export function registerExecutionStorage(context: vscode.ExtensionContext, report: (text: string) => void): void {
	const warned = new Set<string>();
	const sample = () => {
		for (const folder of vscode.workspace.workspaceFolders || []) {
			if (folder.uri.scheme !== "file") { continue; }
			const root = folder.uri.fsPath;
			try {
				const storage = prepareExecutionStorage(root);
				if (storage.releasedBytes) {
					report(`Released ${storage.releasedBytes} bytes of executor recovery reserve in ${root}.`);
				}
				if (storage.availableBytes >= 1024 * 1024 * 1024) {
					warned.delete(root);
				} else if (!warned.has(root)) {
					warned.add(root);
					report(`Low execution storage in ${root}: ${storage.availableBytes} bytes available.`);
					void vscode.window.showWarningMessage(
						`TARS execution storage is low in ${folder.name}.`, "Inspect Storage",
					).then(choice => {
						if (choice) { return vscode.commands.executeCommand("tars.executionStorage", root); }
						return undefined;
					});
				}
			} catch (error) {
				report(`Execution storage check failed for ${root}: ${String(error)}`);
			}
		}
	};
	context.subscriptions.push(vscode.commands.registerCommand("tars.executionStorage", async (requested?: string) => {
		const folders = (vscode.workspace.workspaceFolders || []).filter(folder => folder.uri.scheme === "file");
		const folder = folders.find(item => item.uri.fsPath === requested)
			|| (folders.length === 1 ? folders[0] : await vscode.window.showWorkspaceFolderPick());
		if (!folder || folder.uri.scheme !== "file") { return; }
		const root = folder.uri.fsPath;
		try {
			const free = (availableStorageBytes(root) / 1024 / 1024).toFixed(1);
			const action = await vscode.window.showInformationMessage(
				`${folder.name}: ${free} MiB available. Operation journals and user artifacts are preserved.`,
				"Release Recovery Reserve", "Show Command Logs",
			);
			if (action === "Release Recovery Reserve") {
				const released = releaseRecoveryReserve(root);
				report(`Execution storage recovery in ${root}: released ${released} bytes; no command retried.`);
				await vscode.window.showInformationMessage(
					`Released ${(released / 1024 / 1024).toFixed(1)} MiB. No commands were executed or retried.`,
				);
			} else if (action === "Show Command Logs") {
				await vscode.commands.executeCommand(
					"revealFileInOS", vscode.Uri.file(path.join(root, ".tars", "shell-output")),
				);
			}
		} catch (error) {
			await vscode.window.showErrorMessage(`TARS storage recovery failed: ${String(error)}`);
		}
	}));
	sample();
	const timer = setInterval(sample, 60_000);
	context.subscriptions.push({ dispose: () => clearInterval(timer) });
}
