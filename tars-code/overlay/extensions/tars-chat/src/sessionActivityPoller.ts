import type { Disposable } from "./host";
import { backendScopeId } from "./backendSessionScope";

const POLL_INTERVAL_MS = 3000;

export interface SessionActivityPollerOptions {
	serverUrl: () => string;
	requestHeaders: () => Record<string, string>;
	nodeFetch: typeof globalThis.fetch;
	broadcastToWebviews: (message: Record<string, unknown>) => void;
	hasOpenWebviews: () => boolean;
	tarsDiagLine: (line: string) => void;
}

function sameMembers(left: string[], right: string[]): boolean {
	if (left.length !== right.length) {
		return false;
	}
	return left.every((value, index) => value === right[index]);
}

export function startSessionActivityPolling(opts: SessionActivityPollerOptions): Disposable {
	let lastActive: string[] = [];
	let lastScope = "";
	let inFlight = false;

	const tick = async (): Promise<void> => {
		if (inFlight || !opts.hasOpenWebviews()) {
			return;
		}
		inFlight = true;
		const url = opts.serverUrl();
		const scope = backendScopeId(url);
		if (scope !== lastScope) {
			lastScope = scope;
			lastActive = [];
			opts.broadcastToWebviews({ type: "sessionActivity", activeSessionIds: [] });
		}
		try {
			const res = await opts.nodeFetch(`${url}/api/sessions/active`, {
				headers: opts.requestHeaders(),
				signal: AbortSignal.timeout(5000),
			});
			if (!res.ok || scope !== backendScopeId(opts.serverUrl())) {
				return;
			}
			const payload = await res.json() as { active?: unknown };
			if (scope !== backendScopeId(opts.serverUrl())) return;
			const active = Array.isArray(payload.active)
				? payload.active.map((value) => String(value)).filter((value) => value.length > 0).sort()
				: [];
			if (sameMembers(active, lastActive)) {
				return;
			}
			lastActive = active;
			opts.broadcastToWebviews({ type: "sessionActivity", activeSessionIds: active });
		} catch (err) {
			opts.tarsDiagLine(`session activity poll failed: ${String(err)}`);
		} finally {
			inFlight = false;
		}
	};

	void tick();
	const timer = setInterval(() => {
		void tick();
	}, POLL_INTERVAL_MS);

	return {
		dispose: () => {
			clearInterval(timer);
		},
	};
}
