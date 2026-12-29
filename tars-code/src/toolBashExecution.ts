/* eslint-disable local/code-no-unexternalized-strings */
import * as crypto from "crypto";
import * as os from "os";
import * as path from "path";
import { spawn } from "child_process";

import { enrichedEnv, shellArgv } from "./shellEnv";
import { acceptOperation, appendOperationJournal, operationIdentity, OperationIdentity, recoverOperation } from "./operationJournal";
import { PROCESS_TREE_OPTIONS, recordShellOutput, registerShellProcess, ShellExecutionMetadata, signalProcessTree, TarsChildProcess, unregisterShellProcess } from "./shellProcessRegistry";
import { shellTimeoutMsFromArgs } from "./shellTimeout";
import { startupExecutionPolicy, validateExecutionAuthorization, executionEnvironment } from './executionPolicy';
import { prepareExecutionStorage, storedOutputLimit } from "./executionStorage";
import type { ExecutionTiming } from "./executionTiming";
import { ShellOutputLog } from "./shellOutputLog";
import { BoundedShellOutput } from "./boundedShellOutput";

export interface TerminalSink {
	write(chunk: string): void;
}

const ANSI_DIM = "\x1b[2m";
const ANSI_BOLD = "\x1b[1m";
const ANSI_RED = "\x1b[31m";
const ANSI_GREEN = "\x1b[32m";
const ANSI_RESET = "\x1b[0m";

const MAX_CAPTURED_CHARS = 256 * 1024;
const MAX_TERMINAL_STREAM_BYTES = 512 * 1024;

function shellOutputLogPath(cwd: string): string {
	const root = cwd || os.tmpdir();
	const dir = path.join(root, ".tars", "shell-output");
	const stamp = new Date().toISOString().replace(/[:.]/g, "-");
	const suffix = crypto.randomBytes(4).toString("hex");
	return path.join(dir, `${stamp}-${suffix}.log`);
}

function timeoutOrigin(args: Record<string, any>): string {
	if (args.timeout_seconds !== undefined && args.timeout_seconds !== null && args.timeout_seconds !== "") {
		return "timeout_seconds";
	}
	if (typeof args.timeout_class === "string" && args.timeout_class.trim()) {
		return "timeout_class";
	}
	return "default";
}

/** Never let persistence trouble turn an already-started operation into an unhandled callback error. */
function journalAfterSpawn(
	cwd: string,
	identity: OperationIdentity,
	state: string,
	details: Record<string, unknown>,
	pty: TerminalSink,
): boolean {
	try {
		appendOperationJournal(cwd, identity, state, details);
		return true;
	} catch (error: any) {
		pty.write(`${ANSI_RED}operation journal ${state} failed: ${error?.message || String(error)}${ANSI_RESET}\r\n`);
		return false;
	}
}

function signalProcessGroup(
	proc: TarsChildProcess,
	signal: NodeJS.Signals,
	pty: TerminalSink,
	cwd: string,
	identity: OperationIdentity,
	reason: string,
	timeoutSource?: string,
): boolean {
	const details = { reason, signal, pid: proc.pid, pgid: proc.pid, timeoutOrigin: timeoutSource };
	journalAfterSpawn(cwd, identity, "signal_intent", details, pty);
	let outcome = "signaled";
	try {
		signalProcessTree(proc, signal);
	} catch (err: any) {
		outcome = err?.code === "ESRCH" ? "gone" : "failed";
		if (outcome === "failed") {
			pty.write(`${ANSI_RED}${signal} failed: ${String(err)}${ANSI_RESET}\r\n`);
		}
	}
	journalAfterSpawn(cwd, identity, "signal", { ...details, outcome }, pty);
	return outcome === "signaled";
}

export function executeBash(
	command: string,
	args: Record<string, any>,
	cwd: string,
	metadata: ShellExecutionMetadata,
	pty: TerminalSink,
): Promise<string> {
	const auth = metadata.authorization;
	if (auth) validateExecutionAuthorization(auth, { call_id: metadata.callId || '', name: 'Shell', args }, auth.context.local_root);
	else if (startupExecutionPolicy.configured) throw new Error('BLOCKED: Shell execution descriptor required');
	if (auth && metadata.sessionId !== auth.descriptor.session_id) throw new Error('BLOCKED: Shell session identity changed');
	if (auth && (command !== auth.descriptor.args.command || cwd !== auth.descriptor.local_cwd)) throw new Error('BLOCKED: Shell execution arguments changed');
	const timeoutMs = auth ? auth.descriptor.execution.timeout_seconds * 1000 : shellTimeoutMsFromArgs(args);
	const timeoutSource = timeoutOrigin(args);
	const identity = operationIdentity(metadata);
	const [defaultShell, ...defaultArgs] = shellArgv(command);
	const shell = auth?.descriptor.execution.executable ?? defaultShell;
	const shellArgs = auth ? auth.descriptor.execution.argv.slice(1) : defaultArgs;
	let outputLogPath: string;
	let outputLimit: number;
	let priorOperationChecked = false;
	try {
		const previous = recoverOperation(cwd, identity);
		if (previous !== undefined) { return Promise.resolve(previous); }
		priorOperationChecked = true;
		const storageRoot = identity.journalRoot ?? cwd;
		const storage = prepareExecutionStorage(storageRoot);
		if (storage.releasedBytes) {
			pty.write(`${ANSI_DIM}Released executor recovery reserve; operation journals are preserved.${ANSI_RESET}\r\n`);
		}
		outputLimit = storedOutputLimit(storageRoot);
		outputLogPath = shellOutputLogPath(storageRoot);
		const recovered = acceptOperation(cwd, identity, {
			tool: "Shell",
			command,
			timeoutMs,
			timeoutOrigin: timeoutSource,
			outputPath: outputLogPath,
		});
		if (recovered !== undefined) { return Promise.resolve(recovered); }
	} catch (error: any) {
		metadata.onReceipt?.({ state: priorOperationChecked ? "not_executed" : "unknown", code: null, output_truncated: false });
		pty.write(`${ANSI_RED}Execution storage/acceptance failed before spawn: ${error.message || error}${ANSI_RESET}\r\n`);
		const outcome = priorOperationChecked ? "No command executed." : "Prior execution could not be verified.";
		return Promise.resolve(`ERROR: operation acceptance persistence failed: ${error.message || error}. ${outcome} Inspect execution storage in TARS; do not retry uncertain prior operations.`);
	}

	pty.write(`${ANSI_BOLD}$ ${command}${ANSI_RESET}\r\n`);

	return new Promise((resolve) => {
		if (auth) validateExecutionAuthorization(auth, { call_id: metadata.callId || '', name: 'Shell', args }, auth.context.local_root);
		const proc = spawn(shell, shellArgs, {
			cwd,
			env: auth ? { ...executionEnvironment } : enrichedEnv(),
			stdio: ["ignore", "pipe", "pipe"],
			...PROCESS_TREE_OPTIONS,
		});
		journalAfterSpawn(cwd, identity, "launch", { pid: proc.pid, pgid: proc.pid, outputPath: outputLogPath, timeoutMs, timeoutOrigin: timeoutSource }, pty);
		registerShellProcess(proc, command, cwd, timeoutMs, metadata, identity);
		const outputLog = new ShellOutputLog(outputLogPath, outputLimit,
			() => { proc.stdout.pause(); proc.stderr.pause(); },
			() => { proc.stdout.resume(); proc.stderr.resume(); });

		const captured = new BoundedShellOutput(MAX_CAPTURED_CHARS);
		let terminalBytes = 0;
		let terminalTruncated = false;
		let timedOut = false;
		let settled = false;
		const processTiming: ExecutionTiming = {};
		let processStartClock: number | undefined;
		let cleanupTimer: NodeJS.Timeout | undefined;
		let forceKillTimer: NodeJS.Timeout | undefined;

		const onData = (buf: Buffer) => {
			recordShellOutput(proc, buf.length);
			const text = buf.toString("utf-8");
			if (terminalBytes < MAX_TERMINAL_STREAM_BYTES) {
				const remainingTerminalBytes = MAX_TERMINAL_STREAM_BYTES - terminalBytes;
				if (buf.length <= remainingTerminalBytes) {
					pty.write(text);
					terminalBytes += buf.length;
				} else {
					pty.write(buf.subarray(0, remainingTerminalBytes).toString("utf-8"));
					terminalBytes = MAX_TERMINAL_STREAM_BYTES;
					terminalTruncated = true;
					pty.write(`\r\n${ANSI_DIM}terminal stream truncated at ${MAX_TERMINAL_STREAM_BYTES} bytes; stored output: ${outputLogPath}${ANSI_RESET}\r\n`);
				}
			} else if (!terminalTruncated) {
				terminalTruncated = true;
				pty.write(`\r\n${ANSI_DIM}terminal stream truncated at ${MAX_TERMINAL_STREAM_BYTES} bytes; stored output: ${outputLogPath}${ANSI_RESET}\r\n`);
			}
			captured.append(text);
			outputLog.write(buf);
		};
		proc.stdout.on("data", onData);
		proc.stderr.on("data", onData);

		const finish = async (code: number | null, signal: NodeJS.Signals | null, killedBackground: boolean) => {
			if (settled) {
				return;
			}
			settled = true;
			clearTimeout(timeoutTimer);
			if (cleanupTimer) { clearTimeout(cleanupTimer); }
			if (forceKillTimer) { clearTimeout(forceKillTimer); }
			proc.stdout.destroy();
			proc.stderr.destroy();
			unregisterShellProcess(proc);
			await outputLog.finish();
			journalAfterSpawn(cwd, identity, "exit", { code, signal, pid: proc.pid, pgid: proc.pid, timedOut, killedBackground, timeoutMs, timeoutOrigin: timeoutSource }, pty);
			const exitText = signal ? `${ANSI_DIM}[exited ${signal}]${ANSI_RESET}` : code === 0 ? `${ANSI_GREEN}${ANSI_DIM}[exit 0]${ANSI_RESET}` : `${ANSI_RED}${ANSI_DIM}[exit ${code}]${ANSI_RESET}`;
			pty.write(`${exitText}\r\n\r\n`);

			let result = captured.text.trim() || "(no output)";
			if (captured.truncated) { result += `\n…(head/tail capture limited to ${MAX_CAPTURED_CHARS} characters; stored output: ${outputLogPath})`; }
			else if (terminalTruncated) { result += `\n(stored output: ${outputLogPath})`; }
			if (outputLog.truncated) { result += `\n(stored output truncated at ${outputLimit} bytes to preserve execution storage; remaining bytes were not retained)`; }
			if (outputLog.error) { result += `\n(full stream log failed: ${outputLog.error})`; }
			if (timedOut) {
				result += `\n(local shell timed out after ${timeoutMs / 1000}s; external work it started may continue. Reconcile its outcome before a conflicting operation)`;
			} else if (killedBackground) {
				result += "\n(killed: remaining background processes after shell exit)";
			} else if (code !== 0 && code !== null) {
				result += `\n(exit code: ${code})`;
			}
			metadata.onReceipt?.({
				state: timedOut ? "timed_out" : signal || killedBackground || code === null ? "unknown" : "exited",
				code: timedOut || signal || killedBackground ? null : code,
				output_truncated: captured.truncated || outputLog.truncated || !!outputLog.error,
			});
			metadata.onTiming?.(processTiming);
			const inlineOutput = !captured.truncated && !terminalTruncated && outputLog.matchesText(captured.text);
			const persisted = journalAfterSpawn(cwd, identity, "receipt", {
				result: result.trim(), code, signal,
				...(inlineOutput ? { outputPath: null, outputDisposition: "inline_receipt", inlineOutput: captured.text } : {}),
			}, pty);
			if (persisted && inlineOutput) {
				try { outputLog.releaseInlineCopy(); }
				catch (error) { pty.write(`${ANSI_DIM}Output log retained: ${String(error)}${ANSI_RESET}\r\n`); }
			}
			resolve(result.trim());
		};

		const timeoutTimer = setTimeout(() => {
			timedOut = true;
			signalProcessGroup(proc, "SIGTERM", pty, cwd, identity, "execution_timeout", timeoutSource);
			forceKillTimer = setTimeout(() => {
				if (!settled) {
					signalProcessGroup(proc, "SIGKILL", pty, cwd, identity, "execution_timeout_escalation", timeoutSource);
					finish(null, "SIGKILL", false);
				}
			}, 2000);
		}, timeoutMs);

		proc.on("spawn", () => {
			processTiming.process_started_at = Date.now() / 1000;
			processStartClock = performance.now();
			journalAfterSpawn(cwd, identity, "running", { pid: proc.pid, pgid: proc.pid, outputPath: outputLogPath, timeoutMs, timeoutOrigin: timeoutSource }, pty);
		});
		proc.on("exit", (code, signal) => {
			processTiming.process_exited_at = Date.now() / 1000;
			if (processStartClock !== undefined) processTiming.process_duration_seconds = (performance.now() - processStartClock) / 1000;
			cleanupTimer = setTimeout(() => {
				const killedBackground = signalProcessGroup(proc, "SIGTERM", pty, cwd, identity, "post_shell_exit_cleanup", timeoutSource);
				if (killedBackground) {
					forceKillTimer = setTimeout(() => {
						signalProcessGroup(proc, "SIGKILL", pty, cwd, identity, "post_shell_exit_cleanup_escalation", timeoutSource);
						finish(code, signal, true);
					}, 1000);
					return;
				}
				finish(code, signal, false);
			}, 250);
		});
		proc.on("close", (code, signal) => {
			if (timedOut) { signalProcessGroup(proc, "SIGKILL", pty, cwd, identity, "execution_timeout_close_cleanup", timeoutSource); }
			finish(code, signal, false);
		});
		proc.on("error", async (err) => {
			journalAfterSpawn(cwd, identity, "spawn_error", { error: err.message, pid: proc.pid, pgid: proc.pid, timeoutMs, timeoutOrigin: timeoutSource }, pty);
			if (settled) { return; }
			settled = true;
			clearTimeout(timeoutTimer);
			if (cleanupTimer) { clearTimeout(cleanupTimer); }
			if (forceKillTimer) { clearTimeout(forceKillTimer); }
			proc.stdout.destroy();
			proc.stderr.destroy();
			unregisterShellProcess(proc);
			await outputLog.finish();
			pty.write(`${ANSI_RED}spawn error: ${err.message}${ANSI_RESET}\r\n\r\n`);
			journalAfterSpawn(cwd, identity, "receipt", { result: `ERROR: spawn failed: ${err.message}` }, pty);
			resolve(`ERROR: spawn failed: ${err.message}`);
		});
	});
}
