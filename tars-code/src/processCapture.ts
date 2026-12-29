import { spawn } from "child_process";

import { enrichedEnv } from "./shellEnv";

const MAX_CAPTURE_BYTES = 1_000_000;

export function spawnCapture(
	executable: string,
	args: string[],
	options: { cwd: string; timeoutMs: number; maxOutputBytes?: number; env?: NodeJS.ProcessEnv },
): Promise<{ stdout: string; stderr: string; code: number | null }> {
	return new Promise((resolve) => {
		const proc = spawn(executable, args, {
			cwd: options.cwd,
			env: options.env ?? enrichedEnv(),
			stdio: ["ignore", "pipe", "pipe"],
			windowsHide: true,
		});
		const maxOutputBytes = options.maxOutputBytes ?? MAX_CAPTURE_BYTES;
		let stdout = "";
		let stderr = "";
		let stdoutBytes = 0;
		let stderrBytes = 0;
		let outputLimitReached = false;
		let settled = false;
		const finish = (code: number | null, error?: Error) => {
			if (settled) { return; }
			settled = true;
			clearTimeout(timer);
			resolve({ stdout, stderr: error?.message ?? stderr, code });
		};
		const stopForOutputLimit = () => {
			if (outputLimitReached) { return; }
			outputLimitReached = true;
			try {
				proc.kill("SIGKILL");
			} catch {
				// The process may already have exited while its output is being drained.
			}
		};
		const appendOutput = (chunk: Buffer, stream: "stdout" | "stderr") => {
			if (outputLimitReached) { return; }
			const capturedBytes = stream === "stdout" ? stdoutBytes : stderrBytes;
			const remaining = maxOutputBytes - capturedBytes;
			if (remaining <= 0) {
				stopForOutputLimit();
				return;
			}
			const captured = chunk.subarray(0, remaining);
			if (stream === "stdout") {
				stdout += captured.toString();
				stdoutBytes += captured.length;
			} else {
				stderr += captured.toString();
				stderrBytes += captured.length;
			}
			if (captured.length < chunk.length) {
				stopForOutputLimit();
			}
		};
		const timer = setTimeout(() => {
			proc.kill("SIGKILL");
		}, options.timeoutMs);
		proc.stdout.on("data", (d: Buffer) => { appendOutput(d, "stdout"); });
		proc.stderr.on("data", (d: Buffer) => { appendOutput(d, "stderr"); });
		proc.on("close", (code) => {
			finish(code);
		});
		proc.on("error", (err) => {
			finish(-1, err);
		});
	});
}
