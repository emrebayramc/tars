import { spawn } from "child_process";
import * as path from "path";
import { enrichedEnv, resolveExecutable } from "./shellEnv";
import { PROCESS_TREE_OPTIONS, registerShellProcess, signalProcessTree, unregisterShellProcess, ShellExecutionMetadata } from "./shellProcessRegistry";
import { acceptOperation, appendOperationJournal, operationIdentity } from "./operationJournal";
import { startupExecutionPolicy, validateExecutionAuthorization, executionEnvironment } from './executionPolicy';

/** Internal repository-operation transport. Uses the same cancellation registry as Shell. */
export function toolCheckoutCommand(
	args: Record<string, any>, cwd: string, metadata: ShellExecutionMetadata,
): Promise<string> {
	const auth = metadata.authorization;
	if (auth) validateExecutionAuthorization(auth, { call_id: metadata.callId || '', name: 'CheckoutCommand', args }, auth.context.local_root);
	else if (startupExecutionPolicy.configured) throw new Error('BLOCKED: CheckoutCommand execution descriptor required');
	if (auth && metadata.sessionId !== auth.descriptor.session_id) throw new Error('BLOCKED: CheckoutCommand session identity changed');
	if (auth && cwd !== auth.descriptor.local_cwd) throw new Error('BLOCKED: checkout cwd changed');
	const argv: unknown = auth?.descriptor.execution.argv ?? args.argv;
	if (!Array.isArray(argv) || !argv.length || !argv.every(arg => typeof arg === "string" && !arg.includes("\0"))) {
		throw new Error("CheckoutCommand requires a nonempty argv array");
	}
	const executable = path.isAbsolute(argv[0]) || argv[0].includes("/")
		? path.resolve(cwd, argv[0]) : resolveExecutable(argv[0]);
	if (!executable) { throw new Error(`Checkout executable unavailable: ${argv[0]}`); }
	const seconds = auth?.descriptor.execution.timeout_seconds ?? Number(args.timeout_seconds ?? 120);
	if (!Number.isFinite(seconds) || seconds < 1 || seconds > 3600) {
		throw new Error("CheckoutCommand requires a bounded timeout");
	}
	const identity = operationIdentity(metadata);
	const recovered = acceptOperation(cwd, identity, { tool: "CheckoutCommand", argv, timeoutMs: seconds * 1000 });
	if (recovered !== undefined) {
		return Promise.resolve(recovered.startsWith("BLOCKED:") ? JSON.stringify({ returncode: -1, stdout: "", stderr: recovered }) : recovered);
	}
	const journal = (state: string, details: Record<string, unknown>) => {
		try { appendOperationJournal(cwd, identity, state, { timeoutMs: seconds * 1000, ...details }); }
		catch (error) { console.error(`Checkout lifecycle journal failed operation_id=${identity.operationId}: ${String(error)}`); }
	};
	return new Promise(resolve => {
		if (auth) validateExecutionAuthorization(auth, { call_id: metadata.callId || '', name: 'CheckoutCommand', args }, auth.context.local_root);
		const proc = spawn(executable, argv.slice(1), {
			cwd, env: auth ? { ...executionEnvironment } : enrichedEnv(), ...PROCESS_TREE_OPTIONS, stdio: ["ignore", "pipe", "pipe"],
		});
		journal("launch", { pid: proc.pid, pgid: proc.pid });
		registerShellProcess(proc, `${argv[0]} [checkout operation]`, cwd, seconds * 1000, metadata, identity);
		proc.on("spawn", () => journal("running", { pid: proc.pid, pgid: proc.pid }));
		let stdout = "";
		let stderr = "";
		let failure = "";
		let settled = false;
		const stop = (reason: string) => {
			failure = reason;
			journal("signal", { timeoutOrigin: reason === "Checkout command timed out" ? "local_execution_timeout" : undefined, reason: reason === "Checkout command timed out" ? "execution_timeout" : reason, signal: "SIGKILL", pid: proc.pid, pgid: proc.pid, outcome: "attempted" });
			let outcome = "signaled";
			try {
				signalProcessTree(proc, "SIGKILL");
			} catch (error) {
				outcome = (error as NodeJS.ErrnoException).code === "ESRCH" ? "gone" : "failed";
				if (outcome === "failed") { failure += `; kill failed: ${String(error)}`; }
			}
			journal("signal_outcome", { reason: reason === "Checkout command timed out" ? "execution_timeout" : reason, signal: "SIGKILL", pid: proc.pid, pgid: proc.pid, outcome });
		};
		const timer = setTimeout(() => stop("Checkout command timed out"), seconds * 1000);
		const finish = (code: number | null, signal?: string | null) => {
			if (settled) { return; }
			settled = true;
			clearTimeout(timer);
			unregisterShellProcess(proc);
			journal("exit", { code, signal, pid: proc.pid, pgid: proc.pid, failure });
			const result = JSON.stringify({
				returncode: failure || code === null ? -1 : code,
				stdout, stderr: [stderr, failure || (signal ? `Terminated by ${signal}` : "")].filter(Boolean).join("\n"),
			});
			journal("receipt", { result });
			resolve(result);
		};
		const append = (chunk: Buffer, stream: "stdout" | "stderr") => {
			if (failure) { return; }
			if (Buffer.byteLength(stdout) + Buffer.byteLength(stderr) + chunk.length > 1_000_000) {
				stop("Checkout command output exceeded limit");
				return;
			}
			if (stream === "stdout") { stdout += chunk.toString(); } else { stderr += chunk.toString(); }
		};
		proc.stdout.on("data", (chunk: Buffer) => append(chunk, "stdout"));
		proc.stderr.on("data", (chunk: Buffer) => append(chunk, "stderr"));
		proc.on("error", error => { failure = error.message; journal("spawn_error", { error: error.message, pid: proc.pid }); finish(-1); });
		proc.on("close", finish);
	});
}
