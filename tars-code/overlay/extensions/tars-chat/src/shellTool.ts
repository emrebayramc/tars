/* eslint-disable local/code-no-unexternalized-strings */
import { startupExecutionPolicy, validateExecutionAuthorization } from './executionPolicy';

import * as vscode from "vscode";
import {
	activeShellStatusForSession,
	killActiveProcessGroupsForSession as killActiveProcessGroupsForSessionFromRegistry,
	killAllActiveProcessGroups as killAllActiveProcessGroupsFromRegistry,
	ShellExecutionMetadata,
} from "./shellProcessRegistry";

let tarsTerminal: vscode.Terminal | undefined;
let tarsPty: TarsPty | undefined;

const ANSI_DIM = "\x1b[2m";
const ANSI_RED = "\x1b[31m";
const ANSI_RESET = "\x1b[0m";

function toCRLF(s: string): string {
	return s.replace(/\r?\n/g, "\r\n");
}

const MAX_PENDING_OUTPUT_BYTES = 256 * 1024;

class TarsPty implements vscode.Pseudoterminal {
	private writeEmitter = new vscode.EventEmitter<string>();
	private closeEmitter = new vscode.EventEmitter<number | void>();
	private isOpen = false;
	private pendingOutput: string[] = [];
	private pendingOutputBytes = 0;
	private pendingOutputDroppedBytes = 0;

	readonly onDidWrite = this.writeEmitter.event;
	readonly onDidClose = this.closeEmitter.event;

	open(): void {
		this.isOpen = true;
		if (this.pendingOutputDroppedBytes > 0) {
			this.writeEmitter.fire(
				`${ANSI_DIM}…(${this.pendingOutputDroppedBytes} bytes of earlier output dropped — terminal panel was not visible)${ANSI_RESET}\r\n`,
			);
			this.pendingOutputDroppedBytes = 0;
		}
		if (this.pendingOutput.length > 0) {
			for (const chunk of this.pendingOutput) {
				this.writeEmitter.fire(chunk);
			}
			this.pendingOutput = [];
			this.pendingOutputBytes = 0;
		}
		this.writeEmitter.fire(
			`${ANSI_DIM}TARS terminal — output of every bash tool call streams here. ` +
			`Cancel from chat to interrupt.${ANSI_RESET}\r\n\r\n`,
		);
	}

	close(): void {
		this.isOpen = false;
		this.pendingOutput = [];
		this.pendingOutputBytes = 0;
		this.pendingOutputDroppedBytes = 0;
		tarsTerminal = undefined;
		tarsPty = undefined;
	}

	handleInput(_data: string): void { }

	write(chunk: string): void {
		const crlf = toCRLF(chunk);
		if (this.isOpen) {
			this.writeEmitter.fire(crlf);
			return;
		}
		// Bounded buffer when the integrated terminal panel is hidden. Before this
		// cap, pendingOutput was an unbounded `string[]`; with the TARS terminal
		// panel collapsed (Cmd+J), every bash tool output accumulated for the life
		// of the extension host. Long agentic sessions trivially blew past V8's
		// 2-3 GiB old-space limit on the extension host (pid 24311, 2026-05-27
		// crash at 2887 MiB). Drop oldest bytes so total stays under the cap.
		this.pendingOutput.push(crlf);
		this.pendingOutputBytes += crlf.length;
		while (this.pendingOutputBytes > MAX_PENDING_OUTPUT_BYTES && this.pendingOutput.length > 0) {
			const dropped = this.pendingOutput.shift()!;
			this.pendingOutputBytes -= dropped.length;
			this.pendingOutputDroppedBytes += dropped.length;
		}
	}
}

function ensureTarsTerminal(): TarsPty {
	if (tarsTerminal && tarsPty) {
		return tarsPty;
	}
	tarsPty = new TarsPty();
	tarsTerminal = vscode.window.createTerminal({
		name: "TARS",
		pty: tarsPty,
		isTransient: false,
	});
	tarsTerminal.show(true);

	const closeListener = vscode.window.onDidCloseTerminal((t) => {
		if (t === tarsTerminal) {
			tarsTerminal = undefined;
			tarsPty = undefined;
			closeListener.dispose();
		}
	});

	return tarsPty;
}

export function killAllActiveProcessGroups(reason = "user_cancellation"): void {
	killAllActiveProcessGroupsFromRegistry((message) => {
		if (tarsPty) {
			tarsPty.write(`${ANSI_RED}${message}${ANSI_RESET}\r\n`);
		}
	}, reason);
	if (tarsPty) {
		tarsPty.write(`\r\n${ANSI_DIM}^C cancelled by user${ANSI_RESET}\r\n\r\n`);
	}
}

export function killActiveProcessGroupsForSession(sessionId: string, reason = "user_cancellation"): number {
	const killed = killActiveProcessGroupsForSessionFromRegistry(sessionId, (message) => {
		if (tarsPty) {
			tarsPty.write(`${ANSI_RED}${message}${ANSI_RESET}\r\n`);
		}
	}, reason);
	if (killed > 0 && tarsPty) {
		tarsPty.write(`\r\n${ANSI_DIM}^C cancelled ${killed} shell process(es) for session ${sessionId.trim()}${ANSI_RESET}\r\n\r\n`);
	}
	return killed;
}

export { activeShellStatusForSession };

import { executeBash } from "./toolBashExecution";
export { readOperationJournal } from "./operationJournal";

export function toolBash(args: Record<string, any>, cwd: string, metadata: ShellExecutionMetadata = {}): Promise<string> {
	if (metadata.authorization) validateExecutionAuthorization(metadata.authorization, { call_id: metadata.callId || '', name: 'Shell', args }, metadata.authorization.context.local_root);
	else if (startupExecutionPolicy.configured) throw new Error('BLOCKED: Shell execution descriptor required');
	const command = args.command || "";
	return executeBash(command, args, cwd, metadata, ensureTarsTerminal());
}
