import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

import { spawnCapture } from "./processCapture";
import { resolveTarsRoot, venvExecutable } from "./runtimePaths";
import { enrichedEnv, resolveExecutable } from "./shellEnv";
import { readWebSearchConfig, type WebSearchConfig } from "./webSearchConfig";

let startupContext: {
	extensionPath: string;
	log: (message: string) => void;
} | undefined;
const startups = new Map<string, Promise<void>>();

export class WebSearchStartupPendingError extends Error {}

async function waitForStartup(pending: Promise<void>, signal?: AbortSignal): Promise<void> {
	if (!signal) { return pending; }
	return new Promise<void>((resolve, reject) => {
		const abort = () => reject(new WebSearchStartupPendingError(
			"Local SearXNG is still starting.", { cause: signal.reason },
		));
		pending.then(resolve, reject).finally(() => signal.removeEventListener("abort", abort));
		if (signal.aborted) { abort(); return; }
		signal.addEventListener("abort", abort, { once: true });
	});
}

export async function ensureWebSearchReady(config: WebSearchConfig, signal?: AbortSignal): Promise<void> {
	if (!startupContext || config.provider.toLowerCase() !== "searxng" || !config.endpoint) {
		return;
	}
	const target = new URL(config.endpoint);
	if (!["localhost", "127.0.0.1", "[::1]"].includes(target.hostname)) { return; }
	const { extensionPath, log } = startupContext;
	const root = resolveTarsRoot(extensionPath);
	if (!root) { return; }
	const helper = path.join(root, "scripts", "searxng_startup.py");
	if (!fs.existsSync(helper)) { return; }
	const key = JSON.stringify([root, config.provider, config.endpoint]);
	let pending = startups.get(key);
	if (!pending) {
		pending = (async () => {
			log(`Starting local SearXNG using ${config.source}.`);
			const venvPython = venvExecutable(root, "python");
			const python = fs.existsSync(venvPython) ? venvPython : resolveExecutable("python3") || "python3";
			const result = await spawnCapture(python, [helper, "--root", root], {
				cwd: root,
				// The helper bounds all subprocesses; allow its complete startup deadline.
				timeoutMs: 140_000,
				env: {
					...enrichedEnv(),
					TARS_WEB_SEARCH_PROVIDER: config.provider,
					TARS_WEB_SEARCH_ENDPOINT: config.endpoint,
					TARS_SEARXNG_PORT: "",
				},
			});
			if (result.stderr.trim()) { log(result.stderr.trim()); }
			if (result.code !== 0) {
				throw new Error(`Local SearXNG startup failed (exit ${result.code}): ${result.stderr.trim()}`);
			}
			log("Local SearXNG is ready.");
		})();
		// Keep the outcome until configuration changes; queries must not relaunch
		// a failed startup and replace its diagnostic with another 30-second wait.
		startups.set(key, pending);
	}
	await waitForStartup(pending, signal);
}

export function initializeWebSearchStartup(
	context: vscode.ExtensionContext,
	log: (message: string) => void,
): void {
	startupContext = { extensionPath: context.extensionUri.fsPath, log };
	const start = async () => {
		try {
			await ensureWebSearchReady(readWebSearchConfig());
		} catch (error) {
			const message = `Web search startup failed: ${error instanceof Error ? error.message : String(error)}`;
			log(message);
			void vscode.window.showWarningMessage(message);
		}
	};
	context.subscriptions.push(vscode.workspace.onDidChangeConfiguration(event => {
		if (event.affectsConfiguration("tars.webSearch") || event.affectsConfiguration("tars.rootPath")) {
			startups.clear();
			void start();
		}
	}));
	void start();
}
