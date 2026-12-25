import { disposeAll, host, type Disposable } from "./host";
import type { RepositoryGroup, SessionSummary } from "./sessionMessages";
import { backendModeForUrl, onDidChangeApiKey } from "./backendConfig";
import { backendScopeId, backendScopedRepositories } from "./backendSessionScope";

const RECONNECT_DELAY_MS = 5000;

export interface SessionListStreamOptions {
	serverUrl: () => string;
	requestHeaders: () => Record<string, string>;
	nodeFetch: typeof globalThis.fetch;
	setLastKnownSessions: (sessions: SessionSummary[]) => void;
	getLastKnownSessions: () => SessionSummary[];
	broadcastToWebviews: (message: Record<string, unknown>) => void;
	tarsDiagLine: (line: string) => void;
	/** The server went away or came back. */
	onConnectionChange: () => void;
}

/**
 * One connection per extension host that carries session-list news only.
 *
 * Titles used to arrive on the per-session watch stream, which forced every
 * watch to stay open for 20s after its turn finished just in case a title
 * landed. This stream is independent of any turn, so watches can close
 * immediately and a single subscriber serves every panel.
 */
export function startSessionListStream(opts: SessionListStreamOptions): Disposable {
	let disposed = false;
	let connected = true;

	const setConnected = (next: boolean): void => {
		if (next === connected) return;
		connected = next;
		opts.onConnectionChange();
	};
	let abort: AbortController | undefined;
	let retryTimer: ReturnType<typeof setTimeout> | undefined;

	const scheduleReconnect = (): void => {
		if (disposed || retryTimer) {
			return;
		}
		retryTimer = setTimeout(() => {
			retryTimer = undefined;
			void connect();
		}, RECONNECT_DELAY_MS);
	};

	const handleEvent = (eventType: string, eventData: string, url: string, scope: string): void => {
		if (eventType !== "sessionsUpdate" || !eventData || scope !== backendScopeId(opts.serverUrl())) {
			return;
		}
		const payload = JSON.parse(eventData) as {
			session_id?: string; sessions?: SessionSummary[]; repositories?: RepositoryGroup[];
		};
		opts.setLastKnownSessions(Array.isArray(payload.sessions) ? payload.sessions : []);
		opts.broadcastToWebviews({
			type: "updateSessions",
			sessionId: payload.session_id,
			sessions: opts.getLastKnownSessions(),
			repositories: Array.isArray(payload.repositories)
				? backendScopedRepositories(url, payload.repositories) : undefined,
			backendEnvironment: backendModeForUrl(url),
			backendScope: scope,
		});
	};

	const connect = async (): Promise<void> => {
		if (disposed) {
			return;
		}
		const controller = new AbortController();
		abort = controller;
		const url = opts.serverUrl();
		const scope = backendScopeId(url);
		try {
			const res = await opts.nodeFetch(`${url}/api/sessions/stream`, {
				headers: opts.requestHeaders(),
				signal: controller.signal,
			});
			if (!res.ok || !res.body) {
				opts.tarsDiagLine(`session list stream: HTTP ${res.status}; retrying`);
				return;
			}
			setConnected(true);
			const reader = res.body.getReader();
			const decoder = new TextDecoder();
			let buffer = "";
			let eventType = "";
			let eventData = "";
			while (true) {
				const { done, value } = await reader.read();
				if (done || controller.signal.aborted) {
					break;
				}
				buffer += decoder.decode(value, { stream: true });
				const lines = buffer.split("\n");
				buffer = lines.pop() || "";
				for (const rawLine of lines) {
					const line = rawLine.replace(/\r$/, "");
					if (line.startsWith("event: ")) {
						eventType = line.slice(7).trim();
					} else if (line.startsWith("data: ")) {
						eventData = line.slice(6);
					} else if (line === "" && eventType) {
						handleEvent(eventType, eventData, url, scope);
						eventType = "";
						eventData = "";
					}
				}
			}
		} catch (err) {
			if (!controller.signal.aborted) {
				opts.tarsDiagLine(`session list stream: ${String(err)}`);
			}
		} finally {
			if (abort === controller) {
				abort = undefined;
				if (disposed) return;
				setConnected(false);
				scheduleReconnect();
			}
		}
	};

	const reconnect = (): void => {
		if (retryTimer) clearTimeout(retryTimer);
		retryTimer = undefined;
		const previous = abort;
		abort = undefined;
		previous?.abort();
		void connect();
	};
	const configurationListener = disposeAll(
		host().settings.onDidChange(affects => {
			if (affects("serverUrl")) reconnect();
		}),
		onDidChangeApiKey(reconnect),
	);

	void connect();

	return {
		dispose: () => {
			disposed = true;
			configurationListener.dispose();
			if (retryTimer) {
				clearTimeout(retryTimer);
				retryTimer = undefined;
			}
			abort?.abort();
			abort = undefined;
		},
	};
}
