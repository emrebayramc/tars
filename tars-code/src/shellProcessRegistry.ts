/* eslint-disable local/code-no-unexternalized-strings */
import { ChildProcessByStdio, spawn } from "child_process";
import { Readable } from "stream";
import { appendOperationJournal, operationIdentity, OperationIdentity } from "./operationJournal";
import type { ExecutionAuthorization } from './executionPolicy';
import type { ExecutionTiming } from './executionTiming';

export type TarsChildProcess = ChildProcessByStdio<null, Readable, Readable>;

export interface ShellExecutionReceipt {
	state: "exited" | "timed_out" | "unknown" | "not_executed";
	code: number | null;
	output_truncated: boolean;
}

export interface ShellExecutionMetadata {
	sessionId?: string;
	callId?: string;
	authorization?: ExecutionAuthorization;
	onReceipt?: (receipt: ShellExecutionReceipt) => void;
	onTiming?: (timing: ExecutionTiming) => void;
}

export interface ActiveShellStatus {
	sessionId: string;
	callId: string;
	command: string;
	pid?: number;
	startedAtMs: number;
	elapsedSeconds: number;
	timeoutSeconds: number;
	cwd: string;
	outputBytes: number;
	lastOutputAtMs?: number;
}

interface ActiveShellProcess {
	proc: TarsChildProcess;
	sessionId: string;
	callId: string;
	command: string;
	startedAtMs: number;
	timeoutMs: number;
	cwd: string;
	identity?: OperationIdentity;
	outputBytes: number;
	lastOutputAtMs?: number;
}

const activeChildProcesses = new Set<TarsChildProcess>();
const activeShellProcesses = new Map<TarsChildProcess, ActiveShellProcess>();
const cancellationTimers = new Map<TarsChildProcess, NodeJS.Timeout>();
const CANCELLATION_GRACE_MS = 1000;

/** Own process group, so that one signal reaches everything a command started; Windows has no such groups. */
export const PROCESS_TREE_OPTIONS = { detached: process.platform !== "win32", windowsHide: true };

export function signalProcessTree(proc: TarsChildProcess, signal: NodeJS.Signals | 0): void {
	if (process.platform === "win32") {
		// Nothing asks a windowless program to stop, so every signal ends the tree.
		// Only a running command still leads to the programs it started.
		if (proc.pid === undefined || proc.exitCode !== null || proc.signalCode !== null) {
			throw Object.assign(new Error("The command has ended"), { code: "ESRCH" });
		}
		if (signal !== 0) {
			spawn("taskkill", ["/T", "/F", "/PID", String(proc.pid)], { stdio: "ignore", windowsHide: true })
				.on("error", error => console.error(`Could not stop a command: ${String(error)}`));
		}
		return;
	}
	if (proc.pid !== undefined) {
		process.kill(-proc.pid, signal);
		return;
	}
	proc.kill(signal);
}

function isNoSuchProcessError(err: unknown): boolean {
	return typeof err === "object" && err !== null && "code" in err && (err as NodeJS.ErrnoException).code === "ESRCH";
}

function trySignalProcessTree(
	proc: TarsChildProcess,
	signal: NodeJS.Signals | 0,
	onOutput?: (text: string) => void,
): "signaled" | "gone" | "failed" {
	try {
		signalProcessTree(proc, signal);
		return "signaled";
	} catch (err) {
		if (isNoSuchProcessError(err)) {
			return "gone";
		}
		onOutput?.(`${signal} failed: ${String(err)}`);
		return "failed";
	}
}

function commandPreview(command: string): string {
	const oneLine = command.replace(/\s+/g, " ").trim();
	return oneLine.length <= 160 ? oneLine : `${oneLine.slice(0, 159)}…`;
}

export function registerShellProcess(
	proc: TarsChildProcess,
	command: string,
	cwd: string,
	timeoutMs: number,
	metadata: ShellExecutionMetadata,
	identity?: OperationIdentity,
): void {
	activeChildProcesses.add(proc);
	const identityForProcess = identity ?? operationIdentity(metadata);
	activeShellProcesses.set(proc, {
		proc,
		sessionId: identityForProcess.sessionId,
		callId: identityForProcess.callId,
		command,
		startedAtMs: Date.now(),
		timeoutMs,
		cwd,
		identity: identityForProcess,
		outputBytes: 0,
	});
}

export function recordShellOutput(proc: TarsChildProcess, bytes: number): void {
	const active = activeShellProcesses.get(proc);
	if (active) {
		active.outputBytes += bytes;
		active.lastOutputAtMs = Date.now();
	}
}

export function unregisterShellProcess(proc: TarsChildProcess): void {
	// Closing the leader's streams does not prove redirected descendants exited.
	// Keep the original escalation deadline while its process group still exists.
	if (cancellationTimers.has(proc) && proc.pid !== undefined && trySignalProcessTree(proc, 0) !== "gone") {
		return;
	}
	clearTimeout(cancellationTimers.get(proc));
	cancellationTimers.delete(proc);
	activeChildProcesses.delete(proc);
	activeShellProcesses.delete(proc);
}

function cancelProcessGroup(proc: TarsChildProcess, onOutput?: (text: string) => void, reason = "cancellation"): number {
	// Repeated Stop requests must not postpone an already scheduled escalation.
	if (cancellationTimers.has(proc)) {
		return 0;
	}
	const meta = activeShellProcesses.get(proc);
	const journal = (signal: NodeJS.Signals, outcome: string, signalReason: string) => {
		if (!meta?.identity) { return; }
		try { appendOperationJournal(meta.cwd, meta.identity, outcome === "attempted" ? "signal" : "signal_outcome", { reason: signalReason, signal, outcome, pid: proc.pid, pgid: proc.pid, cancellationOrigin: reason, timeoutMs: meta.timeoutMs }); }
		catch (error) { console.error(`Operation termination journal failed: ${String(error)}`); }
	};
	journal("SIGTERM", "attempted", reason);
	const termResult = trySignalProcessTree(proc, "SIGTERM", onOutput);
	journal("SIGTERM", termResult, reason);
	if (termResult === "gone") {
		unregisterShellProcess(proc);
		return 0;
	}
	if (termResult === "failed") {
		journal("SIGKILL", "attempted", `${reason}_immediate_escalation`);
		const killResult = trySignalProcessTree(proc, "SIGKILL", onOutput); journal("SIGKILL", killResult, `${reason}_immediate_escalation`);
		return killResult === "signaled" ? 1 : 0;
	}
	// Successful signal delivery does not mean the group obeyed it. The timer
	// must survive leader completion when descendants outlive its stdio streams.
	const timer = setTimeout(() => {
		cancellationTimers.delete(proc);
		journal("SIGKILL", "attempted", `${reason}_escalation`);
		const killResult = trySignalProcessTree(proc, "SIGKILL", onOutput); journal("SIGKILL", killResult, `${reason}_escalation`);
		if (killResult === "gone" || (killResult === "signaled" && (proc.exitCode !== null || proc.signalCode !== null))) {
			// An exited leader will not emit another close event to release tracking.
			unregisterShellProcess(proc);
		}
	}, CANCELLATION_GRACE_MS);
	cancellationTimers.set(proc, timer);
	return 1;
}

export function killAllActiveProcessGroups(onOutput?: (text: string) => void, reason = "global_cancellation"): void {
	for (const proc of activeChildProcesses) {
		cancelProcessGroup(proc, onOutput, reason);
	}
}

export function killActiveProcessGroupsForSession(
	sessionId: string,
	onOutput?: (text: string) => void,
	reason = "session_cancellation",
): number {
	const sid = sessionId.trim();
	if (!sid) {
		return 0;
	}
	let killed = 0;
	for (const [proc, meta] of activeShellProcesses) {
		if (meta.sessionId !== sid) {
			continue;
		}
		killed += cancelProcessGroup(proc, onOutput, reason);
	}
	return killed;
}

export function activeShellStatusForSession(sessionId: string): ActiveShellStatus[] {
	const sid = sessionId.trim();
	if (!sid) {
		return [];
	}
	const now = Date.now();
	return Array.from(activeShellProcesses.values())
		.filter(meta => meta.sessionId === sid)
		.map(meta => ({
			sessionId: meta.sessionId,
			callId: meta.callId,
			command: commandPreview(meta.command),
			pid: meta.proc.pid,
			startedAtMs: meta.startedAtMs,
			elapsedSeconds: Math.max(0, Math.floor((now - meta.startedAtMs) / 1000)),
			timeoutSeconds: Math.floor(meta.timeoutMs / 1000),
			cwd: meta.cwd,
			outputBytes: meta.outputBytes,
			lastOutputAtMs: meta.lastOutputAtMs,
		}));
}
