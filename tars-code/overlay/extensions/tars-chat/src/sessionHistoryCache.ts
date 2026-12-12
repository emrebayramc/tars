import * as vscode from "vscode";
import { backendScopeId } from "./backendSessionScope";
import { serverUrl } from "./backendConfig";
import type { SessionHistoryCacheEntry } from "./sessionHistoryReconcile";

export { reconcileHistoryPayload, type SessionHistoryCacheEntry } from "./sessionHistoryReconcile";

/**
 * A durable per-session transcript replica so a session click / IDE reopen
 * pulls only the appended tail from the backend instead of the whole history.
 *
 * This is a UI cache, never the source of truth: the backend still owns
 * canonical state. A fresh machine has no cache, so the backend falls back to
 * sending the full history (see `session_history_delta.py`).
 */

const CACHE_VERSION = 1;
const MAX_ENTRY_BYTES = 2 * 1024 * 1024;
const MAX_CACHE_BYTES = 16 * 1024 * 1024;
const MAX_CACHE_FILES = 64;
const MAX_CACHE_AGE_MS = 7 * 24 * 60 * 60 * 1000;

type StoredEntry = SessionHistoryCacheEntry & { v: number };

let baseUri: vscode.Uri | undefined;
let cacheMutations = Promise.resolve();

export function configureSessionHistoryCache(globalStorageUri: vscode.Uri): void {
	const root = vscode.Uri.joinPath(globalStorageUri, "session-history");
	baseUri = root;
	void enqueueCacheMutation(() => pruneSessionHistoryCache(root)).catch(() => undefined);
}

function enqueueCacheMutation(mutate: () => Promise<void>): Promise<void> {
	const operation = cacheMutations.then(mutate);
	cacheMutations = operation.catch(() => undefined);
	return operation;
}

function isMissing(error: unknown): boolean {
	return error instanceof vscode.FileSystemError && error.code === "FileNotFound";
}

async function readCacheDirectory(uri: vscode.Uri): Promise<[string, vscode.FileType][]> {
	try {
		return await vscode.workspace.fs.readDirectory(uri);
	} catch (error) {
		if (isMissing(error)) return [];
		throw error;
	}
}

async function removeCacheFile(uri: vscode.Uri): Promise<void> {
	try {
		await vscode.workspace.fs.delete(uri);
	} catch (error) {
		if (!isMissing(error)) throw error;
	}
}

function usableCacheFile(stat: vscode.FileStat, now: number): boolean {
	return stat.type === vscode.FileType.File
		&& stat.size <= MAX_ENTRY_BYTES
		&& now - stat.mtime < MAX_CACHE_AGE_MS;
}

async function pruneSessionHistoryCache(root: vscode.Uri): Promise<void> {
	const files: { uri: vscode.Uri; stat: vscode.FileStat }[] = [];
	for (const [scope, type] of await readCacheDirectory(root)) {
		if (type !== vscode.FileType.Directory || !/^[a-f0-9]{64}$/.test(scope)) continue;
		const directory = vscode.Uri.joinPath(root, scope);
		for (const [name, fileType] of await readCacheDirectory(directory)) {
			if (fileType !== vscode.FileType.File || !/^[a-zA-Z0-9_-]+\.json$/.test(name)) continue;
			const uri = vscode.Uri.joinPath(directory, name);
			try {
				files.push({ uri, stat: await vscode.workspace.fs.stat(uri) });
			} catch (error) {
				if (!isMissing(error)) throw error;
			}
		}
	}
	const now = Date.now();
	let bytes = 0;
	let count = 0;
	files.sort((a, b) => b.stat.mtime - a.stat.mtime);
	for (const { uri, stat } of files) {
		if (!usableCacheFile(stat, now) || count >= MAX_CACHE_FILES || bytes + stat.size > MAX_CACHE_BYTES) {
			await removeCacheFile(uri);
		} else {
			bytes += stat.size;
			count++;
		}
	}
}

function cacheFileName(sessionId: string): string | undefined {
	const safe = sessionId.replace(/[^a-zA-Z0-9_-]/g, "_");
	return safe ? `${safe}.json` : undefined;
}

function cacheFileUri(sessionId: string): vscode.Uri | undefined {
	const name = cacheFileName(sessionId);
	return baseUri && name ? vscode.Uri.joinPath(baseUri, backendScopeId(serverUrl()), name) : undefined;
}

export async function loadSessionHistoryCache(
	sessionId: string,
): Promise<SessionHistoryCacheEntry | undefined> {
	const uri = cacheFileUri(sessionId);
	if (!uri) {
		return undefined;
	}
	let raw: Uint8Array;
	try {
		if (!usableCacheFile(await vscode.workspace.fs.stat(uri), Date.now())) return undefined;
		raw = await vscode.workspace.fs.readFile(uri);
	} catch {
		return undefined;
	}
	if (raw.byteLength > MAX_ENTRY_BYTES) return undefined;
	try {
		const parsed = JSON.parse(Buffer.from(raw).toString("utf-8")) as StoredEntry;
		if (
			!parsed ||
			parsed.v !== CACHE_VERSION ||
			typeof parsed.fingerprint !== "string" ||
			!Array.isArray(parsed.history) ||
			parsed.historyLength !== parsed.history.length
		) {
			return undefined;
		}
		return {
			historyLength: parsed.historyLength,
			fingerprint: parsed.fingerprint,
			history: parsed.history,
		};
	} catch {
		return undefined;
	}
}

export async function deleteSessionHistoryCache(sessionId: string): Promise<void> {
	const uri = cacheFileUri(sessionId);
	if (uri) {
		await enqueueCacheMutation(() => removeCacheFile(uri));
	}
}

export async function saveSessionHistoryCache(
	sessionId: string,
	entry: SessionHistoryCacheEntry,
): Promise<void> {
	const name = cacheFileName(sessionId);
	const root = baseUri;
	if (!name || !root) return;
	const directory = vscode.Uri.joinPath(root, backendScopeId(serverUrl()));
	const uri = vscode.Uri.joinPath(directory, name);
	await enqueueCacheMutation(async () => {
		const stored: StoredEntry = { v: CACHE_VERSION, ...entry };
		const json = JSON.stringify(stored);
		if (Buffer.byteLength(json, "utf-8") > MAX_ENTRY_BYTES) {
			await removeCacheFile(uri);
		} else {
			await vscode.workspace.fs.createDirectory(directory);
			await vscode.workspace.fs.writeFile(uri, Buffer.from(json, "utf-8"));
		}
		await pruneSessionHistoryCache(root);
	}).catch(() => {
		// A cache write failure only costs a future full pull; never fail the select.
	});
}
