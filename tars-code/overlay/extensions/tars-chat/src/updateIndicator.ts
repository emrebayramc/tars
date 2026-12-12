import * as vscode from "vscode";

import { triggerWorkbenchUpdateInstall } from "./workbenchUpdateFlow";
const UPDATE_TARS = "Update TARS";
const DISMISS_UPDATE = "Dismiss";
const OPEN_DOWNLOAD_PAGE = "Open Download Page";
const DEFAULT_DOWNLOAD_URL = "https://github.com/emrebayramc/tars/releases";
const DEFAULT_RELEASE_MANIFEST_URL = "";
const RELEASE_MANIFEST_TIMEOUT_MS = 8000;
const UPDATE_STARTUP_DELAY_MS = 10_000;
const UPDATE_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000;

export type TarsUpdateStatus = "update" | "current" | "unknown";

type FetchLike = typeof globalThis.fetch;

interface TarsUpdateInfo {
	currentBuild: string;
	latestBuild: string;
	downloadUrl?: string;
}

interface ReleaseManifestDownload {
	platform?: string;
	arch?: string;
	file?: string;
	url?: string;
}

interface ReleaseManifest {
	version?: string;
	downloads?: ReleaseManifestDownload[];
}

let view: vscode.WebviewView | undefined;
let availableUpdate: TarsUpdateInfo | undefined;
const noticeInFlight = new Set<string>();
const notifiedUpdateKeys = new Set<string>();

function updateMessage(latestBuild: string): string {
	return `TARS ${latestBuild} is available. Update TARS to get the latest fixes and features.`;
}

function releaseManifestUrl(): string | undefined {
	const explicit = (vscode.workspace.getConfiguration("tars").inspect<string>("releaseManifestUrl")?.globalValue || "").trim();
	if (!explicit) {
		return undefined;
	}
	const normalizedExplicit = explicit.replace(/\/+$/, "");
	const normalizedDefault = DEFAULT_RELEASE_MANIFEST_URL.replace(/\/+$/, "");
	if (normalizedExplicit === normalizedDefault) {
		return undefined;
	}
	return explicit;
}

function renderUpdateIndicator(): void {
	void vscode.commands.executeCommand("setContext", "tars.updateAvailable", Boolean(availableUpdate));
	if (!view) {
		return;
	}
	if (availableUpdate) {
		view.badge = {
			value: 1,
			tooltip: updateMessage(availableUpdate.latestBuild),
		};
		view.description = `Update ${availableUpdate.latestBuild}`;
	} else {
		view.badge = undefined;
		view.description = undefined;
	}
}

export function setTarsUpdateView(nextView: vscode.WebviewView): void {
	view = nextView;
	renderUpdateIndicator();
}

export function clearTarsUpdateView(disposedView: vscode.WebviewView): void {
	if (view === disposedView) {
		view = undefined;
	}
}

function compareBuildVersions(left: string, right: string): number {
	const leftParts = left.split(/[.-]/).map(part => Number.parseInt(part, 10));
	const rightParts = right.split(/[.-]/).map(part => Number.parseInt(part, 10));
	const length = Math.max(leftParts.length, rightParts.length);
	for (let i = 0; i < length; i++) {
		const a = Number.isFinite(leftParts[i]) ? leftParts[i] : 0;
		const b = Number.isFinite(rightParts[i]) ? rightParts[i] : 0;
		if (a !== b) {
			return a > b ? 1 : -1;
		}
	}
	return 0;
}

function currentPlatformName(): string | undefined {
	if (process.platform === "darwin") {
		return "macOS";
	}
	if (process.platform === "win32") {
		return "Windows";
	}
	if (process.platform === "linux") {
		return "Linux";
	}
	return undefined;
}

function currentPlatformDownloadUrl(manifest: ReleaseManifest): string | undefined {
	const platform = currentPlatformName();
	if (!platform || !Array.isArray(manifest.downloads)) {
		return undefined;
	}
	const download = manifest.downloads.find(item => item.platform === platform && typeof item.url === "string" && item.url.trim());
	return download?.url?.trim();
}

function releaseManifestRequestUrl(): string | undefined {
	const manifestUrl = releaseManifestUrl();
	if (!manifestUrl) {
		return undefined;
	}
	const url = new URL(manifestUrl);
	url.searchParams.set("_", String(Date.now()));
	return url.toString();
}

async function fetchReleaseManifest(fetchImpl: FetchLike, diag?: (line: string) => void): Promise<ReleaseManifest | undefined> {
	const requestUrl = releaseManifestRequestUrl();
	if (!requestUrl) {
		diag?.("release manifest check skipped: no configured releaseManifestUrl");
		return undefined;
	}
	try {
		const res = await fetchImpl(requestUrl, {
			headers: { "Cache-Control": "no-cache" },
			signal: AbortSignal.timeout(RELEASE_MANIFEST_TIMEOUT_MS),
		});
		diag?.(`release manifest check -> HTTP ${res.status}`);
		if (!res.ok) {
			return undefined;
		}
		const body = await res.json() as ReleaseManifest;
		return typeof body === "object" && body !== null ? body : undefined;
	} catch (err) {
		diag?.(`release manifest check failed: ${String(err)}`);
		return undefined;
	}
}

async function notifyAvailableUpdate(info: TarsUpdateInfo, diag?: (line: string) => void): Promise<void> {
	const noticeKey = `${info.currentBuild}|${info.latestBuild}`;
	if (noticeInFlight.has(noticeKey) || notifiedUpdateKeys.has(noticeKey)) {
		return;
	}
	noticeInFlight.add(noticeKey);

	try {
		const pick = await vscode.window.showInformationMessage(
			updateMessage(info.latestBuild),
			UPDATE_TARS,
			DISMISS_UPDATE,
		);
		notifiedUpdateKeys.add(noticeKey);
		if (pick === UPDATE_TARS) {
			await installAvailableTarsUpdate(diag);
		}
	} finally {
		noticeInFlight.delete(noticeKey);
	}
}

async function recordAvailableUpdate(
	currentBuild: string,
	latestBuild: string,
	showNotice: boolean,
	diag?: (line: string) => void,
	downloadUrl?: string,
): Promise<TarsUpdateStatus> {
	availableUpdate = { currentBuild, latestBuild, downloadUrl };
	renderUpdateIndicator();
	if (showNotice) {
		await notifyAvailableUpdate(availableUpdate, diag);
	}
	return "update";
}

export async function openTarsDownloadPage(diag?: (line: string) => void, explicitUrl?: string): Promise<boolean> {
	const targetUrl = explicitUrl || availableUpdate?.downloadUrl || DEFAULT_DOWNLOAD_URL;
	try {
		const opened = await vscode.env.openExternal(vscode.Uri.parse(targetUrl));
		if (!opened) {
			void vscode.window.showWarningMessage(
				`TARS could not open the download page. Go to ${DEFAULT_DOWNLOAD_URL} to download the latest build.`,
			);
		}
		return opened;
	} catch (err) {
		diag?.(`update download open failed: ${String(err)}`);
		void vscode.window.showWarningMessage(
			`TARS could not open the download page. Go to ${DEFAULT_DOWNLOAD_URL} to download the latest build.`,
		);
		return false;
	}
}

async function offerManualDownload(message: string, diag?: (line: string) => void): Promise<void> {
	const pick = await vscode.window.showInformationMessage(message, OPEN_DOWNLOAD_PAGE, DISMISS_UPDATE);
	if (pick === OPEN_DOWNLOAD_PAGE) {
		await openTarsDownloadPage(diag);
	}
}

export async function installAvailableTarsUpdate(diag?: (line: string) => void): Promise<void> {
	if (!availableUpdate) {
		void vscode.window.showInformationMessage("No TARS update is currently detected. Run TARS: Check for Updates to check again.");
		return;
	}

	const handledByWorkbench = await triggerWorkbenchUpdateInstall(diag);
	if (handledByWorkbench) {
		return;
	}

	await offerManualDownload(
		`TARS ${availableUpdate.latestBuild} is available, but the editor updater could not install it automatically. Open the download page to install the latest build.`,
		diag,
	);
}

export async function checkTarsBuildVersion(
	healthRes: Response,
	currentBuild: string,
	showNotice = true,
	diag?: (line: string) => void,
): Promise<TarsUpdateStatus> {
	let body: { build?: string } = {};
	try {
		body = await healthRes.clone().json() as { build?: string };
	} catch {
		return "unknown";
	}

	const serverBuild = body.build;
	if (!serverBuild) {
		return "unknown";
	}

	diag?.(`version check: extension=${currentBuild} server=${serverBuild}`);
	if (compareBuildVersions(serverBuild, currentBuild) <= 0) {
		if (!availableUpdate || compareBuildVersions(availableUpdate.latestBuild, currentBuild) <= 0) {
			availableUpdate = undefined;
			renderUpdateIndicator();
		}
		return "current";
	}

	return recordAvailableUpdate(currentBuild, serverBuild, showNotice, diag);
}

export async function checkTarsReleaseManifest(
	currentBuild: string,
	showNotice = true,
	diag?: (line: string) => void,
	fetchImpl: FetchLike = globalThis.fetch,
): Promise<TarsUpdateStatus> {
	const manifest = await fetchReleaseManifest(fetchImpl, diag);
	const latestBuild = manifest?.version?.trim();
	if (!latestBuild) {
		return "unknown";
	}

	diag?.(`release version check: extension=${currentBuild} latest=${latestBuild}`);
	if (compareBuildVersions(latestBuild, currentBuild) <= 0) {
		if (!availableUpdate || compareBuildVersions(availableUpdate.latestBuild, currentBuild) <= 0) {
			availableUpdate = undefined;
			renderUpdateIndicator();
		}
		return "current";
	}

	return recordAvailableUpdate(
		currentBuild,
		latestBuild,
		showNotice,
		diag,
		manifest ? currentPlatformDownloadUrl(manifest) : undefined,
	);
}

export function startTarsUpdateChecks(
	context: vscode.ExtensionContext,
	currentBuild: string,
	fetchImpl: FetchLike = globalThis.fetch,
	diag?: (line: string) => void,
): void {
	if (!releaseManifestUrl()) {
		diag?.("release manifest checks disabled: no configured releaseManifestUrl");
		return;
	}

	const check = (): void => {
		void checkTarsReleaseManifest(currentBuild, true, diag, fetchImpl);
	};

	const startupTimer = setTimeout(check, UPDATE_STARTUP_DELAY_MS);
	const interval = setInterval(check, UPDATE_CHECK_INTERVAL_MS);
	context.subscriptions.push({
		dispose: () => {
			clearTimeout(startupTimer);
			clearInterval(interval);
		},
	});
}
