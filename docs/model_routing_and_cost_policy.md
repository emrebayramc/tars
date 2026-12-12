# Model routing and cost policy

Reference for how the TARS runtime routes turns and bounds spend. This
describes runtime behavior, not agent procedure. The agent-facing cost rules
are in the always-on core prompt (`<cost>` in
`src/tars/agentic/system_prompt/core.py`).

## Oversized files

- Oversized source files (`TARS_MAX_MODULAR_FILE_LINES`, default 600):
  Write/Create/`MultiFileBulkStrReplace` refuses non-generated source edits that create a file
  over the limit, cross the limit, or leave an already-oversized file at the
  same or higher line count. Read-only inspection is not restricted.
- Scope is application source only (`modularity_guard_covers_path`).
  Shell, SQL, Bazel/Starlark, IaC, data, and docs never trigger the advisory
  or the growth notice.
- The guard runs in two places: `src/tars/agentic/workspace/file_safety.py`
  (backend) and `tars-code/overlay/extensions/tars-chat/src/fileTools.ts`
  (editor). Keep their extension sets and generated-file detection identical,
  and keep automatic extraction for non-generated oversized files.

## Turn routing

- The turn model is the session's pinned model if set, else the coding model.
  There is no per-turn task classifier.
- A PR/code-review turn (`_review_task`) running on the light model switches to
  the coding model for the rest of the turn once its context passes
  `TARS_REVIEW_ESCALATION_CHARS`.

## Tool-surface budgets

- Bounded review turns keep the skill catalog and the local `ReadSkill`
  discovery tool while narrowing the rest of the schema to the read-only
  evidence surface (`Shell` for the one snapshot, `Read`, `FileOutline`,
  `Grep`, `Glob`). Optional packs are not prehydrated. The scope is per-turn, so
  the follow-up fix turn regains the full surface.
- Optional tool packs are prehydrated only for continuation work under the same
  objective root: packs the previous turn used or explicitly requested carry
  over. Tool schemas are billable on every model step, so any other pack must be
  requested with `RequestToolPack`.

## Instruction envelope budgets

- Core system prompt stays under 5KB.
- Project rules come only from `.tars/rules.md`, indexed rather than full-body.
- Project maps cap at 6KB.
- The skill catalog carries names plus one bounded description each; bodies load
  through `ReadSkill`.
- `.cursor/rules/*.mdc` are not loaded. Oversized journals must not ride every
  model call via always-on rules.

## Context size

- When prompt chars hit `TARS_CONTEXT_SUMMARIZE_AT_CHARS` (default 500000), TARS
  summarizes, trims older history, and continues via the existing byte-budget
  replay-pressure path. There are no function-chain count caps.

## Response chaining

Response chaining sends only the new tool outputs or user message together with
the provider's previous response ID (`previous_response_id`), instead of
replaying the whole conversation. TARS's own history stays the source of truth:
whenever a chain cannot be used, TARS rebuilds the input locally.

`TARS_RESPONSES_CHAINING_MODE` selects the mode
(`src/tars/agentic/context/response_chaining.py`):

| Mode | Behavior |
| --- | --- |
| `cross_turn` (default) | Chain between tool steps and across user turns of a session with a picked model. |
| `intra_turn` | Chain only between tool steps of the same turn; every turn starts from local replay. |
| `observe` | Record chain candidates for telemetry but never send a response ID. |
| `off` | No chaining state at all. |

An unknown value means `off`. Even when chaining is on, TARS replays locally
when:

- the provider keeps no response history (`anthropic/` and `local/` models),
- the model changed, the server restarted, or the previous chain failed,
- a QwenCloud response expired or its connection changed,
- the previous provider input exceeded 70% of the context window
  (`TARS_RESPONSE_CHAIN_CONTEXT_WINDOW_FRACTION`, with the window from
  `TARS_RESPONSE_CHAIN_CONTEXT_WINDOW_TOKENS`, default 200000).

The separate 500k-character summarization cap does not reset chains.

## Usage and cost
- Background Task results are delivered as bounded previews and compact status
  references within a 48k-character delivery budget. Undelivered receipts are
  carried to subsequent calls; full results remain available through `AwaitShell`
  rather than being re-inlined on local replay.
- Input totals count context processed on every call, including cached input;
  they are not a count of unique text. Full replay can make this especially
  expensive when the local context has not yet shrunk.
- Cost is estimated only from rates in `TARS_MODEL_PRICING`, a JSON map from
  exact model ID to per-token USD rates with a source. Models without a tariff
  report unknown cost. Cache-write charges are not included because TARS does
  not record `cache_write_tokens`. These are estimates, not invoices.
