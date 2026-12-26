import { spawn } from "child_process";
import * as fs from "fs";
import * as path from "path";

import { host } from "./host";
import { resolveTarsRoot, venvExecutable } from "./runtimePaths";
import { enrichedEnv } from "./shellEnv";

/** The TARS server this computer can run. */
export interface LocalBackend {
	command: string;
	args: string[];
	/** Where it runs. Its settings (`.env`) and chats are here. */
	folder: string;
}

/** The Python that release builds carry; see scripts/bundle-backend.js. */
function bundledPython(): string | undefined {
	if (!process.resourcesPath) return undefined;
	const root = path.join(process.resourcesPath, "backend");
	const python = process.platform === "win32" ? path.join(root, "python.exe") : path.join(root, "bin", "python3");
	return fs.existsSync(python) ? python : undefined;
}

/** A release build runs its own server. The app from source runs the one in its clone. */
export function localBackend(appPath: string, dataFolder: string): LocalBackend | undefined {
	const python = bundledPython();
	if (python) {
		return {
			command: python,
			// Isolated: nothing in the folder or in PYTHON* variables changes what runs. The app's own files stay unchanged.
			args: ["-I", "-B", "-X", "utf8", "-m", "tars.cli"],
			folder: host().settings.get<string>("rootPath")?.trim() || dataFolder,
		};
	}
	const folder = resolveTarsRoot(appPath);
	const command = folder && venvExecutable(folder, "tars");
	return folder && command && fs.existsSync(command) ? { command, args: [], folder } : undefined;
}

/** The model in the folder's settings. The server does not start before one is set. */
export function configuredModel(folder: string): string | undefined {
	const file = path.join(folder, ".env");
	if (!fs.existsSync(file)) return undefined;
	return /^(?:export )?TARS_AGENTIC_MODEL=["']?([^\s"']+)/m.exec(fs.readFileSync(file, "utf8"))?.[1];
}

export function spawnBackend(backend: LocalBackend, args: string[], env: NodeJS.ProcessEnv = {}) {
	return spawn(backend.command, [...backend.args, ...args], {
		cwd: backend.folder, env: { ...enrichedEnv(), ...env }, stdio: ["pipe", "pipe", "pipe"], windowsHide: true,
	});
}

export interface ConfigureReply {
	ok: boolean;
	error?: string;
	/** The provider's HTTP status. */
	status?: number | null;
	models?: string[];
}

/** Lists a provider's models, or tests the settings and saves them. */
export function configureBackend(
	backend: LocalBackend, settings: Record<string, string>, listProvider?: string,
): Promise<ConfigureReply> {
	fs.mkdirSync(backend.folder, { recursive: true });
	return new Promise((resolve, reject) => {
		const child = spawnBackend(backend, ["configure", ...listProvider ? ["--list-models", listProvider] : []]);
		let output = "";
		let problems = "";
		child.stdout.on("data", (chunk: Buffer) => { output += chunk.toString(); });
		child.stderr.on("data", (chunk: Buffer) => { problems += chunk.toString(); });
		child.on("error", reject);
		child.on("close", code => {
			const reply = output.trim().split("\n").pop();
			if (code === 0 && reply) resolve(JSON.parse(reply) as ConfigureReply);
			else reject(new Error(problems.trim().split("\n").pop() || `TARS setup stopped with code ${code}.`));
		});
		child.stdin.on("error", () => { /* The process ended early; "close" reports why. */ });
		child.stdin.end(JSON.stringify(settings));
	});
}
