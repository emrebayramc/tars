import type { SessionStatePayload } from "./sessionMessages";

export interface SessionHistoryCacheEntry {
	historyLength: number;
	fingerprint: string;
	history: NonNullable<SessionStatePayload["history"]>;
}

/**
 * Reconcile a delta-aware state payload against the cached transcript.
 *
 * Returns the full history the webview should render plus the cache entry to
 * persist. `append` concatenates the cached prefix with the new tail; anything
 * else (replace / missing fields / stale cache) trusts the payload's history.
 * Kept free of `vscode` imports so it is unit-testable under plain node.
 */
export function reconcileHistoryPayload(
	payload: SessionStatePayload,
	cached: SessionHistoryCacheEntry | undefined,
): { history: NonNullable<SessionStatePayload["history"]>; entry: SessionHistoryCacheEntry | undefined } {
	const fingerprint = typeof payload.history_fingerprint === "string" ? payload.history_fingerprint : undefined;

	if (payload.history_mode === "append" && cached) {
		const delta = Array.isArray(payload.history_delta) ? payload.history_delta : [];
		const history = cached.history.concat(delta);
		const entry = fingerprint ? { historyLength: history.length, fingerprint, history } : undefined;
		return { history, entry };
	}

	const history = Array.isArray(payload.history) ? payload.history : [];
	const entry = fingerprint ? { historyLength: history.length, fingerprint, history } : undefined;
	return { history, entry };
}
