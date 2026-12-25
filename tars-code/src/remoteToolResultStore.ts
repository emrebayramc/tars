import * as fs from 'fs';
import * as path from 'path';
import { randomUUID, createHash } from 'crypto';

import type { PersistentRemoteToolResultStore, RemoteToolResult } from './remoteToolCoordinator';

const MAX_PERSISTED_REMOTE_TOOL_RESULTS = 200;

interface StoredRemoteToolResult {
	v: 1;
	result: RemoteToolResult;
}

function resultFileName(sessionId: string, turnId: string | number | undefined, callId: string): string {
	const normalizedTurnId = turnId === undefined || turnId === null ? 'unknown' : String(turnId);
	return `${Buffer.from(`${sessionId}\u0000${normalizedTurnId}\u0000${callId}`).toString('base64url')}.json`;
}

function parseStoredResult(raw: string): RemoteToolResult | undefined {
	try {
		const stored = JSON.parse(raw) as Partial<StoredRemoteToolResult>;
		if (
			stored.v !== 1
			|| !stored.result
			|| typeof stored.result.tool_call_id !== 'string'
			|| typeof stored.result.content !== 'string'
		) {
			return undefined;
		}
		return stored.result;
	} catch {
		return undefined;
	}
}

async function renameReplacingExistingFile(temporary: string, target: string): Promise<void> {
	try {
		await fs.promises.rename(temporary, target);
	} catch (error) {
		const code = (error as NodeJS.ErrnoException).code;
		if (code !== 'EEXIST' && code !== 'ENOTEMPTY' && code !== 'EPERM') {
			throw error;
		}
		await fs.promises.unlink(target).catch(unlinkError => {
			if ((unlinkError as NodeJS.ErrnoException).code !== 'ENOENT') {
				throw unlinkError;
			}
		});
		await fs.promises.rename(temporary, target);
	}
}

/**
 * Bounded, per-call durable storage for results that must not be executed again
 * after an extension-host restart.
 */
export class FileRemoteToolResultStore implements PersistentRemoteToolResultStore {
	private knownFileNames: Set<string> | undefined;
	private initializingKnownFiles: Promise<Set<string>> | undefined;
	private pruneQueue = Promise.resolve();

	constructor(
		readonly storageDirectory: string,
	) {
	}

	async load(sessionId: string, turnId: string | number | undefined, callId: string): Promise<RemoteToolResult | undefined> {
		const fileName = resultFileName(sessionId, turnId, callId);
		const knownFileNames = await this.getKnownFileNames();
		if (!knownFileNames.has(fileName)) {
			return undefined;
		}
		try {
			const raw = await fs.promises.readFile(
				path.join(this.storageDirectory, fileName),
				'utf-8',
			);
			return parseStoredResult(raw);
		} catch {
			return undefined;
		}
	}

	/** Global durable acceptance is not tied to a mutable workspace root or bounded result cache. */
	async accept(sessionId: string, callId: string, executionIdentity: string): Promise<boolean> {
		const directory = path.join(this.storageDirectory, 'accepted');
		await fs.promises.mkdir(directory, { recursive: true });
		const filename = path.join(directory, createHash('sha256').update(`${sessionId}\0${callId}`).digest('hex'));
		let file: fs.promises.FileHandle;
		try { file = await fs.promises.open(filename, 'wx'); }
		catch (error) {
			if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error;
			const existing = await fs.promises.readFile(filename, 'utf8');
			if (existing !== executionIdentity) throw new Error('BLOCKED: same call id has a different durable execution identity; do not replay');
			return false;
		}
		try { await file.writeFile(executionIdentity); await file.sync(); }
		finally { await file.close(); }
		return true;
	}

	async save(sessionId: string, turnId: string | number | undefined, results: RemoteToolResult[]): Promise<void> {
		const knownFileNames = await this.getKnownFileNames();
		await fs.promises.mkdir(this.storageDirectory, { recursive: true });
		await Promise.all(results.map(async result => {
			const fileName = resultFileName(sessionId, turnId, result.tool_call_id);
			const target = path.join(this.storageDirectory, fileName);
			const temporary = path.join(this.storageDirectory, `.${fileName}.${randomUUID()}.tmp`);
			const stored: StoredRemoteToolResult = { v: 1, result };
			try {
				await fs.promises.writeFile(temporary, JSON.stringify(stored), { encoding: 'utf-8', mode: 0o600, flag: 'wx' });
				await renameReplacingExistingFile(temporary, target);
			} catch (error) {
				await fs.promises.unlink(temporary).catch(() => undefined);
				throw error;
			}
			knownFileNames.add(fileName);
		}));
		await this.queuePrune(knownFileNames);
	}

	private async queuePrune(knownFileNames: Set<string>): Promise<void> {
		const prune = this.pruneQueue.then(() => this.prune(knownFileNames));
		this.pruneQueue = prune.catch(() => undefined);
		await prune;
	}

	private async getKnownFileNames(): Promise<Set<string>> {
		if (this.knownFileNames) {
			return this.knownFileNames;
		}
		if (!this.initializingKnownFiles) {
			this.initializingKnownFiles = this.readKnownFileNames();
		}
		this.knownFileNames = await this.initializingKnownFiles;
		return this.knownFileNames;
	}

	private async readKnownFileNames(): Promise<Set<string>> {
		try {
			const entries = await fs.promises.readdir(this.storageDirectory, { withFileTypes: true });
			return new Set(entries.filter(entry => entry.isFile() && entry.name.endsWith('.json')).map(entry => entry.name));
		} catch (error) {
			if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
				return new Set();
			}
			throw error;
		}
	}

	private async prune(knownFileNames: Set<string>): Promise<void> {
		const excess = knownFileNames.size - MAX_PERSISTED_REMOTE_TOOL_RESULTS;
		if (excess <= 0) {
			return;
		}
		const entries = await Promise.all(Array.from(knownFileNames, async fileName => ({
			fileName,
			mtimeMs: (await fs.promises.stat(path.join(this.storageDirectory, fileName))).mtimeMs,
		})));
		entries.sort((left, right) => left.mtimeMs - right.mtimeMs || left.fileName.localeCompare(right.fileName));
		const removed = entries.slice(0, excess);
		await Promise.all(removed.map(async ({ fileName }) => {
			await fs.promises.unlink(path.join(this.storageDirectory, fileName));
			knownFileNames.delete(fileName);
		}));
	}
}
