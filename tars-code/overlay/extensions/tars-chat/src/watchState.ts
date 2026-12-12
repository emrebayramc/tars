export interface ContextInspectorPayload {
	version?: number;
	records?: unknown[];
}

export interface SkillsPayload {
	version?: number;
	turn_id?: number;
	active?: unknown[];
	available?: unknown[];
}

export interface ActiveModelPayload {
	version?: number;
	turn_id?: number;
	model?: string;
	display_name?: string;
	tier?: string;
	rationale?: string;
	iteration?: number;
}

export interface UsagePayload {
	version?: number;
	primary_model?: string;
	by_model?: Record<string, {
		calls?: number;
		input_tokens?: number;
		cached_input_tokens?: number;
		output_tokens?: number;
		reasoning_tokens?: number;
		cache_hit_pct?: number;
		estimated_cost_usd?: number | null;
	}>;
	totals?: {
		calls?: number;
		input_tokens?: number;
		cached_input_tokens?: number;
		output_tokens?: number;
		reasoning_tokens?: number;
		total_tokens?: number;
		cache_hit_pct?: number;
		estimated_cost_usd?: number | null;
	};
}

export interface LiveStreamSnapshot {
	turn_uid?: string;
	evidence_round_count?: number;
	progress_lines: string[];
	streaming_text: string;
	reasoning_text?: string;
	commentary_messages?: Array<{ id: string; text: string; after_user_turn_uid?: string }>;
	commentary_count?: number;
	context_inspector?: ContextInspectorPayload;
	skills?: SkillsPayload;
	active_model?: ActiveModelPayload;
	usage?: UsagePayload;
	progress_count: number;
	text_char_count: number;
	reasoning_char_count?: number;
	file_change_count: number;
}

export interface WatchResumeCursor {
	turnUid?: string;
	evidenceRounds?: number;
	progressOffset: number;
	textCharOffset: number;
	reasoningCharOffset: number;
	commentaryOffset: number;
	fileChangeOffset: number;
}

export interface SurfaceState {
	sessionCookie?: string;
	currentSessionId?: string;
	lastConfirmedSessionId?: string;
	watchAbort?: AbortController;
	watchRetryTimer?: ReturnType<typeof setTimeout>;
	lastKnownHistoryLength: number;
	watchResumeCursor: WatchResumeCursor;
	chatStreamOwnsLiveEvents: boolean;
	watchDeliveredTerminalKeys: string[];
}

const MAX_WATCH_TERMINAL_KEYS = 128;

interface TerminalHistoryEntry {
	role?: string;
	content?: string;
	turn_id?: number;
	extras?: {
		approval?: string;
	};
}

export function watchDoneKey(
	sessionId: string,
	payload: { turn_id?: number; request_id?: string; text: string; approval?: string },
): string {
	if (typeof payload.turn_id === 'number') {
		return `done:${sessionId}:${payload.turn_id}`;
	}
	if (payload.request_id) return `done:${sessionId}:request:${payload.request_id}`;
	return `done:${sessionId}:fallback:${payload.approval ?? ''}:${payload.text.slice(0, 200)}`;
}

export function watchErrorKey(sessionId: string, payload: { text: string; turn_uid?: string; turn_id?: number }): string {
	if (typeof payload.turn_id === 'number') return `error:${sessionId}:${payload.turn_id}`;
	if (payload.turn_uid) return `error:${sessionId}:${payload.turn_uid}`;
	return `error:${sessionId}:${payload.text.slice(0, 200)}`;
}

export function markWatchTerminalDelivered(state: SurfaceState, key: string): boolean {
	if (state.watchDeliveredTerminalKeys.includes(key)) {
		return false;
	}
	state.watchDeliveredTerminalKeys.push(key);
	if (state.watchDeliveredTerminalKeys.length > MAX_WATCH_TERMINAL_KEYS) {
		state.watchDeliveredTerminalKeys.splice(
			0,
			state.watchDeliveredTerminalKeys.length - MAX_WATCH_TERMINAL_KEYS,
		);
	}
	return true;
}

export function markWatchTerminalsDeliveredFromHistory(
	state: SurfaceState,
	sessionId: string,
	history?: TerminalHistoryEntry[],
): void {
	for (const entry of history ?? []) {
		if (entry.role !== 'assistant') {
			continue;
		}
		const text = String(entry.content || '').trim();
		if (!text) {
			continue;
		}
		markWatchTerminalDelivered(state, watchDoneKey(sessionId, {
			turn_id: entry.turn_id,
			text,
			approval: entry.extras?.approval,
		}));
	}
}

export function emptyWatchCursor(): WatchResumeCursor {
	return {
		progressOffset: 0,
		textCharOffset: 0,
		reasoningCharOffset: 0,
		commentaryOffset: 0,
		fileChangeOffset: 0,
	};
}

export function watchCursorFromSnapshot(snapshot?: LiveStreamSnapshot | null): WatchResumeCursor {
	return {
		turnUid: snapshot?.turn_uid,
		evidenceRounds: snapshot?.evidence_round_count,
		progressOffset: snapshot?.progress_count ?? 0,
		textCharOffset: snapshot?.text_char_count ?? 0,
		reasoningCharOffset: snapshot?.reasoning_char_count ?? 0,
		commentaryOffset: snapshot?.commentary_count ?? 0,
		fileChangeOffset: snapshot?.file_change_count ?? 0,
	};
}
