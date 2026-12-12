# Glossary

Terms you will meet in the TARS code, with the file to read first. Paths are
under `src/tars/` unless they start with another top-level directory. For how
these pieces fit together, see [`ARCHITECTURE.md`](ARCHITECTURE.md).

## Conversation and turns

**Session.** One conversation: history, turns, pending tool calls and approvals,
repository identity, and transient `_`-prefixed runtime fields, all in one
dict. Saved as JSON under `.tars_sessions/`. See `server/session_store.py`
and `server/server_context.py`.

**Turn.** One user message and all the model and tool work it causes, up to a
terminal answer. Entry point `run_turn` in `turn.py`; the loop is
`run_agentic_turn` in `agentic/turn/turn_loop.py`.

**Turn id, turn uid, turn token.** Three identities stored on the session.
`_current_turn_id` is a per-session counter and `_current_turn_uid` a UUID,
both set in `_apply_user_message` (`server/chat_state.py`). `_turn_token` is
the cancellation fence: when a newer message supersedes a turn, the token
changes, and late model or tool work from the old turn must not finalize
(`server/turn_jobs.py`).

**Steering.** Messages the user sends while a turn is still running. They are
recorded durably on the running turn (`accept_steering` in `turn_steering.py`)
instead of starting a new one. `agentic/turn/wait_steering.py` answers them while a
remote tool call is in progress. See also
[`execution-contract.md`](execution-contract.md).

**Mode.** The chat mode the user picks: `auto`, `execute`, `plan`,
`investigate` or `video` (`chat_modes.py`). The model can ask to switch with
the `SwitchMode` tool; returning to agent mode requires user approval.

**Session model.** A session uses the model picked when it was created
(`agentic/model/session_model.py`); a session without one uses the coding model
(`TARS_CODING_MODEL`). See `agentic/model/model_routing.py`.

## Objective Tree and authority

**Objective Tree.** The durable record of what the user wants, separate from
the assistant's prose. It is a tree of typed nodes, each with an outcome,
acceptance criteria, constraints and status, plus a focused root and an active
step. Defined in `agentic/objective/objective_state.py`; transitions are validated in
`agentic/objective/objective_reducer.py`. It is stored only when objective storage is
configured (`agentic/objective/objective_storage.py`); local development runs without it.

**Objective (root, step).** A node in the tree. The *focused root* is the
current goal; the *active node* is the step selected for execution. The model
changes the tree only through the `UpdateObjectiveTree` tool
(`agentic/objective/objective_tool.py`).

**Primary agent.** The main model loop of a turn, as opposed to a subagent. It
owns interpretation of the user's request, planning and the terminal decision.
See the `agentic/primary/` package.

**Primary admission, primary scope.** At the start of each turn,
`record_primary_user_turn` (`agentic/objective/objective_storage.py`) records the user
message and its provenance. With storage, this runs Objective Tree intake;
without it, it records a minimal scope. The resulting per-turn record is the
*primary scope* (`_primary_turn_scope`), read with `primary_scope_for_state` in
`agentic/primary/primary_turn_scope.py`. It is valid only for the current turn uid and
id.

**Result fence.** The check that a tool call and its result belong to the
current turn and Objective Tree revision before they are accepted. Each call
captures an origin (session, turn, call, revision, root) and results are
validated against it. See `agentic/objective/objective_result_fence.py`, and
`agentic/model/model_result_fence.py` for the same idea applied to model responses.

**Checkpoint.** Two separate things. A *session checkpoint* is the coalesced
session JSON write plus a compact journal for remote calls in flight
(`server/session_checkpoint.py`, `<id>.checkpoint.jsonl`). An *objective
checkpoint* is the write-ahead journal entry made before an Objective Tree
commit, so a crash cannot repeat or lose it (`agentic/objective/objective_checkpoint.py`,
`agentic/objective/objective_checkpoint_runtime.py`).

**Receipt.** A record that something actually happened. An Objective Tree
commit produces a `Receipt` (`agentic/objective/objective_state.py`). Tools produce
execution receipts, such as shell exit status and file-mutation
acknowledgements (`agentic/tools/remote_shell_result.py`,
`agentic/workspace/mutation_receipts.py`). Subagents return a receipt to the parent
(`agentic/subagents/receipt.py`).

**Evidence.** Tool results recorded for the turn and replayed to the model on
later iterations, so its claims can cite what tools returned. See
`agentic/evidence/tool_evidence.py`, `agentic/evidence/evidence_packet.py` and
`agentic/evidence/invocation_evidence.py`. Completion evidence for objectives is checked
in `agentic/objective/objective_acceptance.py`. Background:
[`objective-planning-and-completion.md`](objective-planning-and-completion.md).

**Delivery.** Publishing finished work outside the workspace, such as pushing a
branch or opening a pull request. Each stage is journaled before it runs and
never blindly repeated after a restart. See `agentic/pull_requests/delivery_journal.py`,
`agentic/pull_requests/delivery_execution.py` and `agentic/pull_requests/new_pr_delivery.py`.

## Ending a turn

**Terminal decision, terminal answer.** At the end of a turn the model returns a
typed `TerminalDecision`: the answer text, a status (`completed`,
`needs_input`, `blocked` or `working`; see `turn_status.py`), and an optional
next action. Defined in `agentic/terminal/terminal_decision.py`; rendered by
`agentic/terminal/terminal_rendering.py`. A `working` status publishes progress and the
turn continues. Background: [`terminal-publication.md`](terminal-publication.md).

**Next action, continuation.** A terminal decision can offer one typed next
action (`next_action`, `next_action_kind`, `next_action_scope`). The user, not
the runtime, chooses whether to continue. A selected action is admitted
without reclassifying its intent (`agentic/objective/objective_selected_action.py`), and
an earlier blocker carries into its continuation
(`agentic/primary/continuation_blocker.py`).

## Tools and execution

**Tool pack.** A named group of optional tool schemas (`editing`, `planning`,
`web`, `project`, `browser`, `media`, `mcp`) sent only after the model calls
`RequestToolPack`. Core tools are always sent. See `_TOOL_PACK_CATALOG` in
`agentic/tools/tool_schema.py`.

**Execution policy, approval.** Optional operator rules, fixed at startup, that
allow, deny or require exact user approval for each tool call
(`execution_policy.py`). Separately, the `Shell` tool has a required typed
argument `approval_required` that the model sets; approval is never inferred
from command text. Approval requests are published by
`agentic/turn/turn_tool_approval.py`. See
[`execution_permissions.md`](execution_permissions.md).

**Remote executor.** A client that runs tools in the user's workspace instead
of on the backend, normally the editor extension. It declares itself with
`X-Tool-Execution: remote` and lists the tools it supports
(`remote_execution_capabilities.py`). Tool calls reach it through
`server/remote_tool_inbox.py` and results come back on `POST /api/tool-results`.
The executor is `tars-code/overlay/extensions/tars-chat/src/toolExecutor.ts`.

**Lease.** A short-lived claim a remote executor takes on a tool call before
running it, so two executors cannot run the same call. When an operator policy
is set, the lease carries an *execution descriptor* that pins exactly what may
run. See `server/remote_tool_lease.py` and `remote_execution_descriptor` in
`server/repository_context.py`.

**Subagent.** A named, visible helper the primary agent starts with the `Task`
tool (`explore`, `shell`, `general`, `best_of_n`, or a profile from
`.tars/subagents.json`) and inspects with `AwaitShell`. It runs with its own
state and tool set, often in an isolated git worktree. See
`agentic/subagents/`.

## Guidance

**Skill.** A Markdown procedure the model loads on demand. The prompt carries
only a name-and-description catalog; the `ReadSkill` tool loads the full text.
Skills come from the workspace (`.tars/skills/`), the user (`~/.tars/skills/`)
and the package (`src/tars/skills/`). See `skills/loader.py` and
`skills/runtime_state.py`.

**Reminder.** A short note recomputed every turn from session state and
prepended to the system prompt, such as a pending todo or a scope hint. Never
stored in history. Providers are listed in `PROVIDERS` in
`agentic/reminders/__init__.py`.

**Rules.** Workspace guidance in `.tars/rules.md`, plus per-user rules in
`~/.tars/user_rules.md` (`project/user_rules.py`). Rules are binding context
for the model, not tool evidence (`agentic/context/workspace_guidance.py`).
