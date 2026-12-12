import * as path from "path";
import * as vscode from "vscode";

const DECLINED_KEY = "tars.declinedWorkspaceFolders";

let workspaceFolderUpdatePending = false;
let changeListener: vscode.Disposable | undefined;
let memento: vscode.Memento | undefined;

export function registerRepositoryWorkspaceFolderListener(
	workspaceState?: vscode.Memento,
): vscode.Disposable {
	memento = workspaceState;
	if (!changeListener) {
		changeListener = vscode.workspace.onDidChangeWorkspaceFolders(() => {
			workspaceFolderUpdatePending = false;
		});
	}
	return {
		dispose: () => {
			changeListener?.dispose();
			changeListener = undefined;
			workspaceFolderUpdatePending = false;
			memento = undefined;
		},
	};
}

function declinedPaths(): string[] {
	return memento?.get<string[]>(DECLINED_KEY) ?? [];
}

function attach(repositoryPath: string): boolean {
	const uri = vscode.Uri.file(repositoryPath);
	const folders = vscode.workspace.workspaceFolders ?? [];
	const name = path.basename(repositoryPath) || repositoryPath;
	workspaceFolderUpdatePending = true;
	const started = vscode.workspace.updateWorkspaceFolders(folders.length, null, { uri, name });
	if (!started) {
		workspaceFolderUpdatePending = false;
	}
	return started;
}

/**
 * Offer to show a repository in the Explorer. Adding the first extra folder turns the window
 * into a multi-root workspace and restarts the extension host, so this is never done implicitly
 * off the back of another action like opening a file.
 */
export async function offerRepositoryWorkspaceFolder(repositoryPath: string): Promise<void> {
	if (!changeListener) {
		registerRepositoryWorkspaceFolderListener(memento);
	}
	const uri = vscode.Uri.file(repositoryPath);
	if (vscode.workspace.getWorkspaceFolder(uri) || workspaceFolderUpdatePending) {
		return;
	}
	const declined = declinedPaths();
	if (declined.includes(repositoryPath)) {
		return;
	}
	const name = path.basename(repositoryPath) || repositoryPath;
	const choice = await vscode.window.showInformationMessage(
		`Show "${name}" in the Explorer?`,
		"Add to Workspace",
		"Not Now",
		"Never",
	);
	if (choice === "Never") {
		await memento?.update(DECLINED_KEY, [...declined, repositoryPath]);
		return;
	}
	if (choice !== "Add to Workspace") {
		return;
	}
	if (!attach(repositoryPath)) {
		vscode.window.showWarningMessage(`tars-chat: could not add "${name}" to the workspace.`);
	}
}
