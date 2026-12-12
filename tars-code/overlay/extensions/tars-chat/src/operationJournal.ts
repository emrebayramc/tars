/* Durable, append-only lifecycle records for locally executed operations. */
import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";
import type { ShellExecutionMetadata } from "./shellProcessRegistry";
import { descriptorIdentity } from './executionPolicy';
import { decodeJournalRecord, encodeJournalRecord } from "./operationJournalCodec";

export interface OperationIdentity { operationId: string; sessionId: string; callId: string; executionIdentity?: string; journalRoot?: string; }
export interface OperationJournalRecord { timestamp: string; state: string; operationId: string; sessionId: string; callId: string; [key: string]: unknown; }

export function operationIdentity(metadata: ShellExecutionMetadata & Partial<OperationIdentity> = {}): OperationIdentity {
	const sessionId = metadata.sessionId?.trim() || "local";
	const callId = metadata.callId?.trim() || crypto.randomUUID();
	return { sessionId, callId, operationId: crypto.createHash("sha256").update(`${sessionId}\0${callId}`).digest("hex"),
		...(metadata.authorization ? { executionIdentity: descriptorIdentity(metadata.authorization.descriptor), journalRoot: metadata.authorization.context.local_root }
			: metadata.executionIdentity ? { executionIdentity: metadata.executionIdentity, journalRoot: metadata.journalRoot } : {}) };
}

function assertJournalFileIdentity(filename: string, identity: OperationIdentity): void {
	if (!identity.executionIdentity) return;
	const stat = fs.lstatSync(filename, { throwIfNoEntry: false });
	if (stat && (!stat.isFile() || stat.isSymbolicLink() || stat.nlink > 1)) throw new Error('BLOCKED: execution journal is not a private regular file');
}

export function operationJournalPath(cwd: string, identity: OperationIdentity): string {
	const filename = crypto.createHash("sha256").update(`${identity.sessionId}\0${identity.callId}`).digest("hex");
	return path.join(identity.journalRoot ?? cwd, ".tars", "operations", `${filename}.jsonl`);
}

/** Repair only an unterminated tail; newline-terminated corruption remains untouched. */
function repairOperationJournalTail(fd: number): void {
	const contents = fs.readFileSync(fd);
	if (contents.length === 0 || contents[contents.length - 1] === 10) { return; }
	const tailStart = contents.lastIndexOf(10) + 1;
	const tail = contents.subarray(tailStart).toString("utf8");
	try {
		JSON.parse(tail);
	} catch (error) {
		if (!(error instanceof SyntaxError)) { throw error; }
		fs.ftruncateSync(fd, tailStart);
		fs.fsyncSync(fd);
		return;
	}
	// A complete JSON value may have lost only its record delimiter.
	fs.writeFileSync(fd, "\n");
	fs.fsyncSync(fd);
}

/** Synchronously flushes a record so accepted work is recoverable before spawn. */
export function appendOperationJournal(cwd: string, identity: OperationIdentity, state: string, details: Record<string, unknown> = {}): void {
	const journalPath = operationJournalPath(cwd, identity);
	assertJournalFileIdentity(journalPath, identity);
	fs.mkdirSync(path.dirname(journalPath), { recursive: true });
	const line = encodeJournalRecord({ timestamp: new Date().toISOString(), state, ...identity, ...details }) + "\n";
	const fd = fs.openSync(journalPath, "a+");
	try {
		repairOperationJournalTail(fd);
		fs.writeFileSync(fd, line);
		fs.fsyncSync(fd);
	} finally { fs.closeSync(fd); }
}

/** Recover prior outcomes without allocating storage or starting another operation. */
function recoveredOperationResult(cwd: string, identity: OperationIdentity): string {
	const records = readOperationJournal(cwd, identity);
	if (identity.executionIdentity && (records.length === 0 || records.some(record => record.executionIdentity !== identity.executionIdentity))) {
		throw new Error('BLOCKED: same operation id has a different execution descriptor; do not replay');
	}
	const completed = [...records].reverse().find(record => typeof record.result === "string");
	if (completed) { return completed.result as string; }
	const latest = records.at(-1);
	return `BLOCKED: operation ${identity.operationId} was already accepted; recorded state=${latest?.state || "unknown"}. Execution outcome is unconfirmed, not failed; do not replay. Inspect ${operationJournalPath(cwd, identity)}.`;
}

export function recoverOperation(cwd: string, identity: OperationIdentity): string | undefined {
	const journalPath = operationJournalPath(cwd, identity);
	assertJournalFileIdentity(journalPath, identity);
	if (!fs.lstatSync(journalPath, { throwIfNoEntry: false })) { return undefined; }
	return recoveredOperationResult(cwd, identity);
}

export function acceptOperation(cwd: string, identity: OperationIdentity, details: Record<string, unknown>): string | undefined {
	const journalPath = operationJournalPath(cwd, identity);
	assertJournalFileIdentity(journalPath, identity);
	fs.mkdirSync(path.dirname(journalPath), { recursive: true });
	let fd: number;
	try { fd = fs.openSync(journalPath, "wx"); }
	catch (error) {
		if ((error as NodeJS.ErrnoException).code !== "EEXIST") { throw error; }
		return recoveredOperationResult(cwd, identity);
	}
	try {
		fs.writeSync(fd, JSON.stringify({ timestamp: new Date().toISOString(), state: "accepted", ...identity, ...details }) + "\n");
		fs.fsyncSync(fd);
	} finally { fs.closeSync(fd); }
	return undefined;
}

/** Read durable records after a stream/session disconnect using the original IDs. */
export function readOperationJournal(cwd: string, metadata: ShellExecutionMetadata & Partial<OperationIdentity>): OperationJournalRecord[] {
	const identity = operationIdentity(metadata);
	try {
		const lines = fs.readFileSync(operationJournalPath(cwd, identity), "utf8").split("\n");
		const records: OperationJournalRecord[] = [];
		for (let index = 0; index < lines.length; index++) {
			const line = lines[index];
			if (!line.trim()) { continue; }
			try { records.push(decodeJournalRecord(line)); }
			catch (error) {
				// Only an unterminated final write may be torn; complete records remain strict.
				if (index !== lines.length - 1 || !(error instanceof SyntaxError)) { throw error; }
			}
		}
		return records;
	} catch (error) {
		if ((error as NodeJS.ErrnoException).code === "ENOENT") { return []; }
		throw error;
	}
}
