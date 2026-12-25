import * as fs from "fs";
import * as path from "path";
import { backendScopeId } from "./backendSessionScope";
import { serverUrl } from "./backendConfig";
import type { SessionHistoryCacheEntry } from "./sessionHistoryReconcile";

export { reconcileHistoryPayload, type SessionHistoryCacheEntry } from "./sessionHistoryReconcile";

/**
 * A durable per-session transcript replica so a session click / app restart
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

let baseDirectory: string | undefined;
let cacheMutations = Promise.resolve();

export function configureSessionHistoryCache(storagePath: string): void {
	const root = path.join(storagePath, "session-history");
	baseDirectory = root;
	void enqueueCacheMutation(() => pruneSessionHistoryCache(root)).catch(() => undefined);
}

function enqueueCacheMutation(mutate: () => Promise<void>): Promise<void> {
	const operation = cacheMutations.then(mutate);
	cacheMutations = operation.catch(() => undefined);
	return operation;
}

function isMissing(error: unknown): boolean {
	return (error as NodeJS.ErrnoException)?.code === "ENOENT";
}

async function readCacheDirectory(directory: string): Promise<fs.Dirent[]> {
	try {
		return await fs.promises.readdir(directory, { withFileTypes: true });
	} catch (error) {
		if (isMissing(error)) return [];
		throw error;
	}
}

async function removeCacheFile(file: string): Promise<void> {
	try {
		await fs.promises.unlink(file);
	} catch (error) {
		if (!isMissing(error)) throw error;
	}
}

function usableCacheFile(stat: fs.Stats, now: number): boolean {
	return stat.isFile()
		&& stat.size <= MAX_ENTRY_BYTES
		&& now - stat.mtimeMs < MAX_CACHE_AGE_MS;
}

async function pruneSessionHistoryCache(root: string): Promise<void> {
	const files: { file: string; stat: fs.Stats }[] = [];
	for (const scope of await readCacheDirectory(root)) {
		if (!scope.isDirectory() || !/^[a-f0-9]{64}$/.test(scope.name)) continue;
		const directory = path.join(root, scope.name);
		for (const entry of await readCacheDirectory(directory)) {
			if (!entry.isFile() || !/^[a-zA-Z0-9_-]+\.json$/.test(entry.name)) continue;
			const file = path.join(directory, entry.name);
			try {
				files.push({ file, stat: await fs.promises.lstat(file) });
			} catch (error) {
				if (!isMissing(error)) throw error;
			}
		}
	}
	const now = Date.now();
	let bytes = 0;
	let count = 0;
	files.sort((a, b) => b.stat.mtimeMs - a.stat.mtimeMs);
	for (const { file, stat } of files) {
		if (!usableCacheFile(stat, now) || count >= MAX_CACHE_FILES || bytes + stat.size > MAX_CACHE_BYTES) {
			await removeCacheFile(file);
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

function cacheFilePath(sessionId: string): string | undefined {
	const name = cacheFileName(sessionId);
	return baseDirectory && name ? path.join(baseDirectory, backendScopeId(serverUrl()), name) : undefined;
}

export async function loadSessionHistoryCache(
	sessionId: string,
): Promise<SessionHistoryCacheEntry | undefined> {
	const file = cacheFilePath(sessionId);
	if (!file) {
		return undefined;
	}
	let raw: Buffer;
	try {
		if (!usableCacheFile(await fs.promises.lstat(file), Date.now())) return undefined;
		raw = await fs.promises.readFile(file);
	} catch {
		return undefined;
	}
	if (raw.byteLength > MAX_ENTRY_BYTES) return undefined;
	try {
		const parsed = JSON.parse(raw.toString("utf-8")) as StoredEntry;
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
	const file = cacheFilePath(sessionId);
	if (file) {
		await enqueueCacheMutation(() => removeCacheFile(file));
	}
}

export async function saveSessionHistoryCache(
	sessionId: string,
	entry: SessionHistoryCacheEntry,
): Promise<void> {
	const name = cacheFileName(sessionId);
	const root = baseDirectory;
	if (!name || !root) return;
	const directory = path.join(root, backendScopeId(serverUrl()));
	const file = path.join(directory, name);
	await enqueueCacheMutation(async () => {
		const stored: StoredEntry = { v: CACHE_VERSION, ...entry };
		const json = JSON.stringify(stored);
		if (Buffer.byteLength(json, "utf-8") > MAX_ENTRY_BYTES) {
			await removeCacheFile(file);
		} else {
			await fs.promises.mkdir(directory, { recursive: true });
			await fs.promises.writeFile(file, json, "utf-8");
		}
		await pruneSessionHistoryCache(root);
	}).catch(() => {
		// A cache write failure only costs a future full pull; never fail the select.
	});
}
