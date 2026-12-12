import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

function findTarsRepoRoot(start: string): string | undefined {
	let dir = path.resolve(start);
	for (let i = 0; i < 14; i++) {
		if (fs.existsSync(path.join(dir, "pyproject.toml")) && fs.existsSync(path.join(dir, "src", "tars", "__init__.py"))) {
			return dir;
		}
		const parent = path.dirname(dir);
		if (parent === dir) { break; }
		dir = parent;
	}
	return undefined;
}

/** Path of an executable in the clone's `.venv` (under `Scripts` with `.exe` on Windows). */
export function venvExecutable(root: string, name: string): string {
	return process.platform === "win32"
		? path.join(root, ".venv", "Scripts", `${name}.exe`)
		: path.join(root, ".venv", "bin", name);
}

// The root comes from user settings or the editor build, never from the
// workspace: TARS launches executables from it.
export function resolveTarsRoot(extensionPath: string): string | undefined {
	const configured = vscode.workspace.getConfiguration("tars").get<string>("rootPath")?.trim();
	if (configured) {
		const root = path.resolve(configured);
		if (fs.existsSync(venvExecutable(root, "tars"))) { return root; }
	}
	return findTarsRepoRoot(path.resolve(extensionPath, "..", "..", "..", ".."));
}
