import * as assert from "assert";
import type { SessionStatePayload } from "./sessionMessages";
import { reconcileHistoryPayload, type SessionHistoryCacheEntry } from "./sessionHistoryReconcile";

type HistoryEntry = NonNullable<SessionStatePayload["history"]>[number];

function msg(content: string): HistoryEntry {
	return { role: "user", content };
}

suite("Session history reconcile", () => {
	test("append concatenates the cached prefix with the delta", () => {
		const cached: SessionHistoryCacheEntry = {
			historyLength: 2,
			fingerprint: "old",
			history: [msg("a"), msg("b")],
		};
		const payload: SessionStatePayload = {
			history: [],
			history_delta: [msg("c")],
			history_mode: "append",
			history_length: 3,
			history_fingerprint: "new",
		};

		const result = reconcileHistoryPayload(payload, cached);

		assert.deepStrictEqual(result.history.map(h => h.content), ["a", "b", "c"]);
		assert.strictEqual(result.entry?.historyLength, 3);
		assert.strictEqual(result.entry?.fingerprint, "new");
	});


	test("append without a cache falls back to the payload history", () => {
		const payload: SessionStatePayload = {
			history: [],
			history_delta: [msg("c")],
			history_mode: "append",
			history_fingerprint: "new",
		};

		const result = reconcileHistoryPayload(payload, undefined);

		assert.deepStrictEqual(result.history, []);
	});

});
