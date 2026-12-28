# TARS architecture

This document describes the implementation in this repository, not a proposed
design. TARS is a Python coding-agent runtime exposed through a FastAPI server,
a terminal client, and a desktop app. The backend owns sessions,
model calls, turns, and the Objective Tree. Depending on the execution context,
tools run in the backend checkout or are dispatched to the app for execution
in the user's workspace. The app is a client and tool executor, not a second
hidden agent loop.

## System at a glance

```text
 Terminal / Android app            Desktop app                 Slack / Telegram
         |                        |                                   |
         |                        | HTTP + SSE                         |
         +------------------------+-----------------------------------+
                                  |
                         FastAPI (src/tars/server/)
                 auth, sessions, streaming, tool-result inbox
                                  |
                         run_turn (src/tars/turn.py)
             turn context, memory, hooks, approvals, finalization
                                  |
                   run_agentic_turn (src/tars/agentic/)
          instructions -> model -> tool batch -> evidence -> model
                      |                        |
        model_provider.py (Responses)     tool dispatch / policy
                                           |                |
                                    backend tools     desktop executor
                                           |                |
                                      workspace / MCP / web

      Session JSON + checkpoint journal       Objective Tree + checkpoints
             (working directory)        (~/.tars/objectives or Azure Blob)
```

The central distinction is between **conversation/session state** (history,
stream progress, pending calls, and recovery data) and **objective authority**
(the committed tree of user intentions and evidence). The latter is not inferred
from a cached session summary when Objective Tree storage is enabled.

## Code map and entry points

| Area | Principal files | Responsibility |
| --- | --- | --- |
| Installation and launch | [`pyproject.toml`](../pyproject.toml), [`cli.py`](../src/tars/cli.py), [`tars-ui.sh`](../scripts/tars-ui.sh) | Python console commands, server/text-mode launch, desktop launch. |
| HTTP application | [`server.py`](../src/tars/server/server.py), [`app_setup.py`](../src/tars/server/app_setup.py), [`server_routes.py`](../src/tars/server/server_routes.py) | Startup policy, app lifespan, middleware, `/api/chat/stream`, route registration. |
| Session transport | [`turn_jobs.py`](../src/tars/server/turn_jobs.py), [`routes_watch.py`](../src/tars/server/routes_watch.py), [`routes_runtime.py`](../src/tars/server/routes_runtime.py) | Submit turns, follow SSE streams, cancel, approve, recover, and publish updates. |
| Turn boundary | [`turn.py`](../src/tars/turn.py), [`turn_lifecycle.py`](../src/tars/turn_lifecycle.py), [`turn_workspace_context.py`](../src/tars/turn_workspace_context.py) | Prepare context, handle typed approval/cancel commands, invoke the agent, run post-turn work. |
| Main agent | [`turn_loop.py`](../src/tars/agentic/turn/turn_loop.py), [`turn_llm.py`](../src/tars/agentic/turn/turn_llm.py) | Iterative model/tool loop and terminal response. |
| Model input | [`turn_loop_instructions.py`](../src/tars/agentic/turn/turn_loop_instructions.py), [`iteration_input.py`](../src/tars/agentic/context/iteration_input.py) | Instructions, conversation history, evidence replay and compaction. |
| Tools | [`tool_schema.py`](../src/tars/agentic/tools/tool_schema.py), [`tool_runtime.py`](../src/tars/agentic/tools/tool_runtime.py), [`tool_dispatch.py`](../src/tars/agentic/tools/tool_dispatch.py) | Tool catalog, function schemas, batch execution, routing to implementations. |
| Objective authority | [`objective_state.py`](../src/tars/agentic/objective/objective_state.py), [`objective_reducer.py`](../src/tars/agentic/objective/objective_reducer.py), [`objective_checkpoint_runtime.py`](../src/tars/agentic/objective/objective_checkpoint_runtime.py) | Typed tree operations, validated commits, checkpoints, evidence and delivery. |
| Desktop app | [`src`](../tars-code/src/), [`src/app`](../tars-code/src/app/), [`media`](../tars-code/media/), [`pages`](../tars-code/pages/) | Session/watch clients and local tool execution; the Electron window, terminals, settings and MCP; page scripts and layout. |
| Other interfaces | [`channels`](../src/tars/channels/), [`slack`](../src/tars/slack/), [`text_mode.py`](../src/tars/text_mode.py), [`mobile/android`](../mobile/android/) | Telegram/Slack adapters, terminal interaction, and an experimental Android client that talks to the backend's HTTP API directly. |
| Model providers | [`model_provider.py`](../src/tars/model_provider.py), [`anthropic_responses.py`](../src/tars/anthropic_responses.py) | One connection path for `openai/`, `azure/`, `qwencloud/` and `local/` models through the OpenAI SDK's Responses API; `anthropic/` models are translated to and from the Messages API. |

The active model/tool iteration lives in `run_agentic_turn`
(`turn_loop.py`); `OrchestratorDecision` in `turn.py` is only its return type.

## Server and turn lifecycle

1. `server.py` and `server_factory.py` freeze the operator execution policy
   before importing workspace-aware runtime code; `app_setup.build_app` constructs
   authentication, `ServerContext`, repositories, channels, objective storage,
   telemetry and the FastAPI lifespan. Startup loads metrics, starts configured
   channels and schedules persisted-session reconciliation.
2. `server.make_app` registers the streaming chat route. `server_routes` adds
   session, state, watch, runtime, repository, workspace,
   media and other routes. The ordinary chat route is in `routes_chat.py`.
3. A request resolves its authenticated user, session and repository context
   through `server_context.get_or_create_state`. Per-session locks serialize
   conflicting updates. The server applies the selected chat mode, model
   policy, question answers, uploads and context from the desktop app before
   creating the user turn.
4. The server assigns a turn identity/token, persists initial state, wires
   progress and SSE signals, and submits `_run_turn` to a single-worker
   `ThreadPoolExecutor` (`turn_jobs.py`, `server_support.py`). The HTTP stream
   observes state; the worker is not owned by the lifetime of one SSE socket.
   `/api/sessions/{id}/watch` can reconnect to the same turn.
5. `turn.run_turn` records objective intake, pins the execution repository,
   emits hooks, prepares memory/skills/project context and handles short
   approval, clarification or cancellation turns. Otherwise it calls
   `run_agentic_turn`. Post-turn bookkeeping records history, metrics and
   knowledge if the turn has not been superseded.
6. `run_turn_completion` saves final state, publishes an update, releases the
   lock and worker, and dispatches a queued follow-up if appropriate. Terminal
   responses and interrupted turns are reflected in the turn journal, not
   merely in an open browser connection.

The turn token is a cancellation/supersession fence: late model or tool work
must not finalize a newer turn. Disconnect handling distinguishes a lost
observer from a truly interrupted turn; restart recovery reconciles persisted
in-flight work before clients resume it. See `src/tars/server/session_recovery.py`,
`src/tars/agentic/turn/restart_resume.py` and
[`session_state_internals.md`](session_state_internals.md).

### Inside one agent iteration

`run_agentic_turn` initializes per-turn evidence and model state, resolves the
latest user's intent against the Objective Tree, builds instructions, and
selects a model. Each iteration:

1. Refreshes instructions and the committed objective projection, assembles
   conversation history and tool evidence, selects tool schemas, and manages
   context pressure.
2. Chooses model/reasoning effort, calls the model through `model_provider.py`
   (the OpenAI SDK's Responses API for `openai/`, `azure/`, `qwencloud/` and
   `local/`; `anthropic_responses.py` translates `anthropic/` calls to the
   Messages API), and emits streaming progress/usage. `turn_llm.py` handles retries,
   cancellation and optional provider response chaining.
3. On a function-call response, parses a batch, applies evidence and execution
   policy gates, possibly publishes an approval request or user question,
   executes permitted calls and checkpoints their results.
4. Rebuilds model input from locally recorded function calls/outputs and a
   compact evidence packet, then repeats. On a response without function
   calls, `working` publishes progress and continues the same turn; terminal
   answers are formatted and published. No fixed main-turn duration or iteration
   count generates a terminal answer or a replacement next action.

Local history and tool evidence are the recovery source of truth. Provider
`previous_response_id` is an optimization, scoped and reset according to
`response_chaining.py`; it is not the only copy of the active chain. Read
replay is revision-aware: mutations invalidate stale file reads. Context
compaction and evidence selection live in `context_pressure.py`,
`replay_evidence.py`, `evidence_packet.py` and related modules. Detailed replay
invariants are in [`session_state_internals.md`](session_state_internals.md).

## Tools and execution boundary

`tool_schema.py` publishes a small core catalog and optional named tool packs;
`RequestToolPack` adds schemas when needed. The catalog includes file/search,
shell, web/browser, MCP, media, objective/evidence and collaboration tools.
`tool_runtime.py` parses model calls, executes batches, bounds tool outputs,
and records progress. `tool_dispatch.execute_tool` applies execution-policy
and task-scope checks before routing to focused implementations (for example
`shell_tools.py`, `tool_file_ops.py`, `search_tools.py`, `mcp_config.py`). Tool
results return to the **same** turn loop as evidence.

The execution policy in `src/tars/execution_policy.py` is frozen from operator
configuration at startup, bound to live session runtime, and consulted at
admission and dispatch. It supports denial/allowlisting and exact approvals;
it is **not** an OS sandbox. Pending approvals store the frozen batch and are
resumed only after a typed approval. The Objective Tree adds a separate semantic
gate for executable work; neither a model-generated argument nor stale session
JSON grants authority by itself. See [`execution_permissions.md`](execution_permissions.md).

For a checkout on the user's machine, calls are dispatched to the app rather
than assuming the backend can read its filesystem. The server exposes pending
calls on the stream/watch state; the app claims execution leases,
performs supported operations against the selected repository, and POSTs
results to `/api/tool-results`. The server's result broker/inbox matches call
IDs and turn identities, journals dispatch/results for recovery, and wakes the
waiting worker. `remote_tool_lease.py` prevents duplicate executors from
claiming the same work. Result delivery, lease renewal and restart-resume
handling are in `routes_runtime.py`, `remote_tool_inbox.py` and
`restart_resume_recovery.py`. The app-side pieces include
`remoteToolExecutionController.ts`, `extensionRemoteToolResults.ts`,
`fileTools.ts`, `app/terminals.ts` and `mcpTools.ts`.

## Session state and recovery

`ServerContext` holds process-lifetime sessions, per-session locks, update
events, ownership/auth configuration, workspace stores and objective-storage
access. The session dictionary contains durable user-visible state (history,
turns, pending approvals, tool calls and repository identity) **and**
underscore-prefixed transient execution fields (callbacks, stream buffers,
in-flight model/evidence state). These are not interchangeable: serialization
filters and rehydrates them in `session_store.py` and `session_helpers.py`.

Session snapshots are JSON files under
`<working_dir>/<TARS_UI_SESSIONS_DIR>` (default `.tars_sessions`).
`session_checkpoint.py` coalesces writes and appends a compact journal for
remote-tool crash windows, with snapshot generations to avoid replaying
stale journal records. `turn_journal.py` records turn status. On startup,
`session_recovery.py` reconciles in-flight persisted sessions before loads or
tool-result delivery treat them as finished; it can resume viable work or
mark an unresumable turn interrupted. A local command that was running when the
server stopped is recorded with an unknown outcome (`interrupted_local_calls.py`),
so the resumed turn checks before repeating it, and a normal shutdown ends
running commands. Resumed turns do not count toward `TARS_MAX_CONCURRENT_TURNS`.
Session exports, turn exports and logs
are exposed by `routes_session_portability.py`. These exports are useful for
debugging, but are not the Objective Tree's authoritative store.

The SSE chat response and independent watch endpoint expose progress,
reasoning/text deltas, tool requests and terminal state. The app's
`sessionController.ts`, `watchStreamController.ts` and page scripts
reconcile reconnects with server state using offsets/cursors. Reconnecting
should not create a second model loop. The user may queue a subsequent
message while a turn finishes; `turn_jobs.py` starts it after cleanup.

## Objective Tree: durable intent and evidence

The Objective Tree records what the user is trying to achieve independently
of the assistant's prose. `objective_state.py` defines strict Pydantic records
for roots/nodes, criteria, status, interpretations, operations, sources and
receipts. `objective_reducer.py` validates transitions; the runtime commits
operations with expected revisions. Each incoming turn is recorded at intake
(`objective_runtime.py`) with primary-agent admission provenance
(`primary_request_provenance.py`); the primary agent's own objective writes
resolve it. `objective_interpretation_recovery.py` only settles checkpointed
legacy intake. A projection of the
committed state is injected into each model iteration. Mutations enter through
`UpdateObjectiveTree`, not direct edits to session JSON.

A completed root stays immutable. A request to replace any existing root is
recorded at intake without changing focus or superseding unresolved restrictions.
Until the successor is committed, previous work cannot execute or mutate; only
the root update, clarification, and exact constraint reads are admitted.
Executable work commits its root and first step together;
an authorized policy or planning change can instead commit a successor root
with no active child. That control-only update changes durable scope without
executing work, and the same turn cannot subsequently execute tools or alter
the tree. The next user turn may select concrete work under the new root.
Both paths use the revision-checked `create_root` action. Intake does not
publish an incomplete proposed root before its safeguards are
verified. Applicable root safeguards carry forward without inheriting
restrictions limited to a completed stage; local-step restrictions do not cross
roots. The tool verifies the complete
successor against the latest user request, recorded prior instructions, and any
explicitly adopted plan before checkpointing it. Verification receives bounded
prior-turn context; a selected question option is linked to its recorded card
before it can establish adoption. Stale advice requests do not themselves impose
permission restrictions.
The complete proposal, each node outcome and its acceptance criteria, and applicable
safeguards are checked separately so unrelated work or false completion criteria
cannot hide in a larger plan. A restriction on a new child that also governs later
steps must be explicit on the successor root; child-local limits stay on the child.
Acceptance criteria are also checked against inherited restrictions, so a criterion
cannot require forbidden work even if it otherwise measures the intended outcome.
New constraints are checked for contradictions with inherited safeguards before
the successor is committed. A conditional prohibition that lasts until permission
is granted can be satisfied by an explicitly user-authorized, atomic root commit
before work starts. A control-only commit executes no work in its turn; an
executable successor may work after the commit. Durable root constraints retain
independent prohibitions; turn-only no-access restrictions do not become perpetual
bans on future work.
For an adopted plan, each named root-wide safeguard must appear explicitly in the
successor root; later user revocations supersede the corresponding plan restriction.
For safeguard checks, a labeled plan is isolated from intervening error replies;
without a labeled plan, bounded prior assistant messages remain available in
chronological order rather than dropping an unstructured proposal.
A proposed permission or result cannot become verified access or completion evidence
through a tree update. The trusted receipt of an explicitly authorized control-only
update records the scope change itself, not completion of a future outcome; no
evidence-recording child is needed for that internal change. Terminal validation
accepts a truthful scope report and next action without treating deliberately
deferred work as unfinished current-turn work; it rejects claims that the future
outcome was executed or completed. A settled
actionable turn can start a successor despite earlier unresolved clarifications;
the commit supersedes them. Answer-only turns and read-only modes cannot do so.

`objective_storage.py` creates the state store and checkpoint store over one
conditional-write container (`objective_blob_container.py`): a local directory
(`TARS_OBJECTIVE_DIR`, default `~/.tars/objectives`) unless
`TARS_OBJECTIVE_CONTAINER_URL` names an Azure Blob container.
`TARS_OBJECTIVE_STORAGE_ENABLED=false` turns storage off. A configured URL must
identify a primary HTTPS container, and credentials come from Azure SDK identity.
There is no implicit migration from legacy objectives. `objective_blob_store.py`
uses conditional version-token commits; `objective_checkpoint_runtime.py` journals the
exact intended operation, claims it, commits it, and settles the checkpoint.
An uncertain commit blocks/reconciles rather than blindly repeating an
external action. Separate delivery/acceptance journals and evidence checks
in `delivery_*.py`, `objective_acceptance*.py` and `evidence_*.py` support
completion claims. See the storage setup in [`../README.md`](../README.md).

## Prompt, model and skills policy

The turn assembles a bounded system instruction set from `system_prompt/`,
workspace rules, project context, active skills, the Objective Tree and
turn-specific evidence. `src/tars/skills/loader.py` discovers project and
built-in skills and formats a name/description catalog;
`src/tars/skills/runtime_state.py` loads a full skill on `ReadSkill`, manages
activation and avoids always injecting every procedure. Working memory,
project maps and prior conversation are prepared at the turn boundary and
then trimmed/summarized under pressure rather than being trusted as fresh
tool evidence.

`model_routing.py` picks the turn model: a pinned session model, else the
coding model. There is no task classifier.
`session_model.py` preserves explicit model
choice. `cost_policy.py`, `tpm_route.py` and
`context_telemetry.py` apply request limits, throughput/context constraints
and telemetry. Defaults and provider identifiers are in `model_catalog.py`
and environment configuration; do not treat a particular deployment name as
an architectural constant. See [`model_routing_and_cost_policy.md`](model_routing_and_cost_policy.md).

## Explicit delegation

The `Task` and `AwaitShell` tools (`agentic/subagents/`) implement named, visible
delegation. Profiles and tool sets determine the child scope; the child runner
has isolated state, bounded iterations and a compact evidence-bearing result
for the parent. `explore_tool.py` is a separate read-oriented exploration
path. Neither child silently replaces the primary turn stream. Isolated
worktree support lives with the subagent workspace helpers.

## Interfaces, deployment and observability

The desktop app is an Electron app. Its main process communicates with FastAPI
over authenticated HTTP/SSE; the pages render chat and send UI actions to it. Backend
configuration, repository identity and execution context are resolved by
the main process rather than inferred from a page alone. The Python text
client uses the same `run_turn` boundary. The optional channel manager starts
Telegram and Slack adapters based on environment settings; the standalone
`tars-slack` entry point is also available.

`src/tars/server/auth.py` and `server_auth.py` enforce server-side identity and
request-origin checks; repository context is pinned for a turn in
`repository_context.py`. `routes_health.py` exposes readiness/health. The
backend runs locally via `scripts/tars-ui.sh` or in a hosted/container setup
(`Dockerfile`, `infra/`); desktop artifacts have a separate build/release path
(`tars-code/`, `.github/workflows/distribute.yml`). Packaging and distribution
details are in [`DISTRIBUTION.md`](DISTRIBUTION.md).

Metrics, per-call usage and cost accounting live in `metrics.py`,
`agentic/usage/_usage.py` and `usage_call_ledger.py`. `context_telemetry.py`
captures input composition and replay pressure; `telemetry.py` configures
optional OpenTelemetry. `session_event_log.py`, turn/session export routes and
server logs help reconstruct a turn. Telemetry is off by default unless its
exporters are configured; secrets and workspace data need the same care in
exports and traces as in the session itself.

## Where to make a change

- Change HTTP semantics in the relevant `server/routes_*.py`, and put shared
  session behavior in `server/server_context.py`, `session_store.py` or `turn_jobs.py`.
- Change model/tool sequencing in `agentic/turn/turn_loop.py` and its focused
  helpers; change provider request/retry behavior in `turn_llm.py`.
- Add a tool by defining its schema/pack, implementing its dispatch and
  accounting for backend **and** desktop execution where applicable.
- Change user intent or completion semantics through typed Objective Tree
  operations/reducer/checkpoint code, not by rewriting cached session fields.
- Change desktop behavior in `tars-code/`, which has its own `AGENTS.md`
  instructions.
- Test across the relevant boundary: `tests/` covers backend turn, storage,
  tool and recovery behavior; the app's `*.test.ts` files cover client
  watch, execution and reconnect behavior.

This map intentionally keeps mechanisms distinct: a successful HTTP stream
is not proof of completed objective work, a completed tool call is not proof
of delivery, and a persisted session snapshot is not a substitute for a
committed Objective Tree operation.
