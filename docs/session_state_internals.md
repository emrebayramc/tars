# Session state internals: checkpoint recovery and evidence replay

Reference for developers changing session persistence, startup recovery, or
active-turn evidence replay. It describes how the runtime must behave, not a
task procedure.

## Checkpoint journals and startup recovery

1. Tag every remote-tool checkpoint-journal record with the persisted snapshot
   generation it extends.
2. Increment and persist the snapshot generation atomically with each session
   JSON replacement. Replay only journal records for the loaded generation;
   stale journals left after a committed replacement must be ignored.
3. The asynchronous journal fsync must never create a journal. Open with `r+`
   so a journal already unlinked by a committed checkpoint is a real miss
   instead of an empty recreated `.checkpoint.jsonl`.
4. Clear a startup-reconciliation completion event before starting the
   background scan. Session loads and `/api/tool-results` must wait for it
   before healing or rejecting an unknown session.
5. Mark claimed resume sessions as recovery-active until their resume worker
   reaches terminal cleanup, so reconnect handling cannot interrupt them.
6. Cover both crash windows: a stale journal after snapshot commit, and
   reconnect/tool-result delivery before startup reconciliation claims the
   session.

## Revision-aware evidence replay

1. Keep local history and tool evidence as the source of truth; never rely on
   hidden provider state.
2. Stamp each read with its path revision and invalidate that path's
   replay/cache entries after TARS mutations.
3. Surface a compact current-evidence packet on every subsequent model step;
   identify stale reads rather than replaying them as current.
4. Preserve compact replay references through call IDs only; do not expose
   backend artifact paths in remote turns.
5. Export per-call replay metrics: read calls, repeat reads, cache replays,
   revision invalidations, agentic model calls, estimated cost, per-bucket
   cache-prefix churn, observed direct prehydrated-tool use, and hydration
   rounds avoided only after that use is observed.
6. Treat classifier diagnoses as working hypotheses. Promote a diagnosis to
   established replay state only when the active model explicitly marks it
   after tool evidence, and retain the supporting call IDs.
7. Validate unchanged-read reuse, mutation invalidation, and active-turn
   diagnosis promotion before changing replay behavior.
8. Treat a provider response chain as an optimization over local evidence.
   Chaining modes and the conditions that force local replay are described in
   [response chaining](model_routing_and_cost_policy.md#response-chaining).

## Messages between sessions

1. `ListSessions` and `SendSessionMessage` (the `sessions` tool pack) reach only
   the same user's sessions on the same backend, in any project.
2. The server journals a message to the recipient's `_session_inbox` before the
   sender gets a receipt (`server/session_messaging.py`).
3. A running recipient reads it at its next model step. An idle one is never
   started; it reads the message on its next turn. A message that arrives while
   a turn is ending waits for the next one.
4. Messages enter as developer context, never as user history. They cannot be
   quoted as a user instruction, answer an approval or change restrictions.
5. A message is marked read only after the provider accepts the request that
   carried it, so a crash can repeat a message but not lose it. Older read
   messages then leave the inbox; the transcript keeps their text.

## Related

- `docs/model_routing_and_cost_policy.md` for routing, budgets, and envelope
  budgets.
- `docs/tars_behavior_change.md` for short-context architecture and
  skills-first behavior-change policy.
