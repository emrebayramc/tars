import * as vscode from "vscode";

const INSTALL_AND_RESTART = "Install and Restart";
const LATER = "Later";

const WORKBENCH_UPDATE_COMMANDS = {
	check: ["update.checkForUpdate", "update.check"],
	download: ["update.downloadUpdate", "update.downloadNow"],
	install: ["update.installUpdate", "update.install"],
	restart: ["update.restartToUpdate", "update.restart"],
} as const;

interface WorkbenchUpdateState {
	type?: string;
	reason?: unknown;
}

let downloadWatchInFlight = false;

function delay(ms: number): Promise<void> {
	return new Promise(resolve => setTimeout(resolve, ms));
}

async function currentWorkbenchUpdateState(diag?: (line: string) => void): Promise<WorkbenchUpdateState | undefined> {
	try {
		return await vscode.commands.executeCommand<WorkbenchUpdateState>("_update.state");
	} catch (err) {
		diag?.(`workbench update state unavailable: ${String(err)}`);
		return undefined;
	}
}

async function executeFirstAvailableCommand(commands: readonly string[], diag?: (line: string) => void): Promise<boolean> {
	for (const command of commands) {
		try {
			await vscode.commands.executeCommand(command);
			diag?.(`executed ${command}`);
			return true;
		} catch (err) {
			diag?.(`${command} failed: ${String(err)}`);
		}
	}
	return false;
}

async function promptInstallAndRestart(stateType: "ready" | "downloaded", diag?: (line: string) => void): Promise<boolean> {
	const pick = await vscode.window.showInformationMessage(
		"A TARS update is ready. Do you want to install it now? The editor will restart.",
		INSTALL_AND_RESTART,
		LATER,
	);
	if (pick !== INSTALL_AND_RESTART) {
		return true;
	}
	if (stateType === "ready") {
		return executeFirstAvailableCommand(WORKBENCH_UPDATE_COMMANDS.restart, diag);
	}
	return executeFirstAvailableCommand(WORKBENCH_UPDATE_COMMANDS.install, diag);
}

async function watchForDownloadedUpdate(diag?: (line: string) => void): Promise<void> {
	if (downloadWatchInFlight) {
		return;
	}
	downloadWatchInFlight = true;
	try {
		for (let attempt = 0; attempt < 45; attempt++) {
			await delay(2_000);
			const stateType = (await currentWorkbenchUpdateState(diag))?.type || "unknown";
			diag?.(`workbench update watch state: ${stateType}`);
			if (stateType === "downloaded" || stateType === "ready") {
				await promptInstallAndRestart(stateType, diag);
				return;
			}
			if (stateType === "disabled") {
				return;
			}
		}
	} finally {
		downloadWatchInFlight = false;
	}
}

export async function triggerWorkbenchUpdateInstall(diag?: (line: string) => void): Promise<boolean> {
	const state = await currentWorkbenchUpdateState(diag);
	const stateType = state?.type || "unknown";
	diag?.(`workbench update state: ${stateType}`);

	if (stateType === "ready" || stateType === "downloaded") {
		return promptInstallAndRestart(stateType, diag);
	}
	if (stateType === "available for download") {
		const started = await executeFirstAvailableCommand(WORKBENCH_UPDATE_COMMANDS.download, diag);
		if (started) {
			void vscode.window.showInformationMessage("TARS update download started. You will be asked to install when it is ready.");
			void watchForDownloadedUpdate(diag);
		}
		return started;
	}
	if (stateType === "checking for updates" || stateType === "downloading" || stateType === "updating" || stateType === "overwriting") {
		void vscode.window.showInformationMessage(`TARS update is already ${stateType}.`);
		if (stateType === "downloading" || stateType === "updating" || stateType === "overwriting") {
			void watchForDownloadedUpdate(diag);
		}
		return true;
	}
	if (stateType === "disabled") {
		diag?.(`workbench updater disabled: reason=${String(state?.reason ?? "unknown")}`);
		return false;
	}

	const checkStarted = await executeFirstAvailableCommand(WORKBENCH_UPDATE_COMMANDS.check, diag);
	if (checkStarted) {
		void vscode.window.showInformationMessage("TARS is checking for updates.");
		return true;
	}
	return false;
}
