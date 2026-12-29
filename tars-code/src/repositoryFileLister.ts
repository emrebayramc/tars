import { spawn } from "child_process";
import * as fs from "fs";
import * as path from "path";

const MAX_GIT_OUTPUT_BYTES = 32 * 1024 * 1024;

function normalizeRel(rel: string): string {
	return rel.replace(/\\/g, "/");
}

function runGitLsFiles(repositoryPath: string, ...which: string[]): Promise<{ stdout: string; status: number | null }> {
	return new Promise((resolve) => {
		const proc = spawn(
			"git",
			["ls-files", "-z", ...which],
			{ cwd: repositoryPath, stdio: ["ignore", "pipe", "ignore"], windowsHide: true },
		);
		const chunks: Buffer[] = [];
		let bytes = 0;
		let overflowed = false;
		proc.stdout.on("data", (chunk: Buffer) => {
			bytes += chunk.length;
			if (bytes > MAX_GIT_OUTPUT_BYTES) {
				overflowed = true;
				proc.kill("SIGKILL");
				return;
			}
			chunks.push(chunk);
		});
		proc.on("close", (code) => {
			resolve({ stdout: Buffer.concat(chunks).toString("utf8"), status: overflowed ? null : code });
		});
		proc.on("error", () => {
			resolve({ stdout: "", status: null });
		});
	});
}

async function fromGit(repositoryPath: string): Promise<string[] | null> {
	const [result, deleted] = await Promise.all([
		runGitLsFiles(repositoryPath, "--cached", "--others", "--exclude-standard"),
		runGitLsFiles(repositoryPath, "--deleted"),
	]);
	if (result.status !== 0) {
		return null;
	}
	const stdout = result.stdout;
	if (!stdout) {
		return [];
	}
	const gone = new Set(deleted.stdout.split("\0"));
	return [...new Set(stdout.split("\0"))]
		// A name that ends in a slash is another repository inside this one.
		.filter((s) => s.length > 0 && !s.endsWith("/") && !gone.has(s))
		.filter((rel) => !rel.startsWith("../") && !path.isAbsolute(rel));
}

async function walkFallback(repositoryPath: string): Promise<string[]> {
	const out: string[] = [];
	const stack: string[] = [repositoryPath];
	while (stack.length > 0) {
		const current = stack.pop();
		if (!current) {
			continue;
		}
		let entries: fs.Dirent[];
		try {
			entries = await fs.promises.readdir(current, { withFileTypes: true });
		} catch {
			continue;
		}
		for (const entry of entries) {
			if (entry.name === ".git" || entry.name === "node_modules") {
				continue;
			}
			const abs = path.join(current, entry.name);
			if (entry.isDirectory()) {
				stack.push(abs);
				continue;
			}
			if (!entry.isFile()) {
				continue;
			}
			out.push(normalizeRel(path.relative(repositoryPath, abs)));
		}
	}
	return out;
}

export async function listRepositoryFiles(repositoryPath: string): Promise<string[]> {
	const files = (await fromGit(repositoryPath)) ?? (await walkFallback(repositoryPath));
	files.sort((left, right) => left.localeCompare(right));
	return files;
}
