# `tars.agentic` package map

This package holds the agent turn loop, the model-facing tools, the Objective
Tree, and the code that turns model output into a terminal answer. Its modules
are grouped into subpackages by responsibility. This page says what each
subpackage does and which modules to open first. For how the pieces fit
together, read [`docs/ARCHITECTURE.md`](../../../docs/ARCHITECTURE.md).

## Why there are so many small files

TARS edits its own code, and its modularity guard blocks edits that push a
source file past 600 lines. The limit is `_DEFAULT_MAX_MODULAR_FILE_LINES = 600`
in [`workspace/file_safety.py`](workspace/file_safety.py) (override with
`TARS_MAX_MODULAR_FILE_LINES`). The codebase follows the same limit, so a
feature is usually split across several modules with a shared prefix inside
one subpackage.

Most subpackage `__init__.py` files hold only a docstring; `subagents/`,
`reminders/` and `system_prompt/` also hold code. Import from the module that
owns the code, for example
`from tars.agentic.tools.tool_dispatch import execute_tool`.

## Where a turn enters

`src/tars/turn.py` `run_turn` calls
`objective/objective_storage.record_primary_user_turn`, then
`turn/turn_loop.run_agentic_turn`. Tool calls then go
`tools/tool_batch_entry.execute_tool_batch` → `tools/tool_batch` → either the
editor (remote execution) or `tools/tool_batch_local` →
`tools/tool_runtime._execute_single_tool` → `tools/tool_dispatch.execute_tool`.

## Subpackages

Counts are modules, not counting `__init__.py`.

| Package | Files | Job | Open first |
| --- | --- | --- | --- |
| [`turn/`](turn/) | 25 | The per-turn model/tool loop: turn state, instruction assembly, provider calls, events, commentary, questions, tool approvals and resuming approved batches, steering while a remote tool runs, the terminal phase, and resuming a turn after a backend restart. | `turn_loop.py`, `turn_llm.py`, `turn_state.py` |
| [`model/`](model/) | 15 | Model selection and routing, provider streaming, retries and cancellation, request admission and token reservation, reasoning effort, and fencing model responses against current user authority. | `model_routing.py`, `model_catalog.py`, `llm_runtime.py` |
| [`context/`](context/) | 23 | Each iteration's model input: instructions, history, workspace guidance, replayed evidence, compaction under context pressure, context telemetry, provider `previous_response_id` chaining with bounded replay, and the project-notes tools. | `iteration_input.py`, `instructions.py`, `context_pressure.py`, `response_chaining.py` |
| [`tools/`](tools/) | 30 | Tool schemas, packs and definitions; batch admission and execution; dispatch to implementations; dedup, timeouts and result limits; and waiting for, timing out and recovering tool calls the editor executes (the server side is `src/tars/server/remote_tool_*.py`). | `tool_schema.py`, `tool_batch.py`, `tool_dispatch.py`, `remote_tool_bridge.py` |
| [`workspace/`](workspace/) | 18 | Workspace tool implementations: shell, search, explore, Read, file edits and the safety and modularity guards around writes, and running repository commands on the executor that owns the checkout. | `shell_tools.py`, `tool_file_ops.py`, `file_safety.py` |
| [`integrations/`](integrations/) | 9 | Web search and fetch, GitHub-aware fetching, MCP configuration, and image, video and narration generation. | `web_fetch.py`, `web_search.py`, `mcp_config.py` |
| [`evidence/`](evidence/) | 13 | Records of what tools actually did and returned (invocation records, tool evidence, the action log), so later steps and terminal answers can cite them. | `evidence_packet.py`, `invocation_evidence.py`, `tool_evidence.py` |
| [`objective/`](objective/) | 42 | The Objective Tree: typed state and operations, the reducer, storage and checkpoints, turn intake and conversation transitions, step admission, result fences, acceptance, and the tree tools. | `objective_state.py`, `objective_reducer.py`, `objective_storage.py` |
| [`primary/`](primary/) | 17 | The primary agent's authority: turn scope, restrictions, planning updates, and the work and constraint decisions it commits with its terminal answer. | `primary_turn_scope.py`, `primary_tool_schema.py`, `primary_terminal_contract.py` |
| [`terminal/`](terminal/) | 8 | The terminal decision the model returns at the end of a turn: schema, provider transport, rendering, and one-shot repair of rejected decisions. | `terminal_decision.py`, `terminal_schema.py`, `terminal_rendering.py` |
| [`pull_requests/`](pull_requests/) | 31 | Pull-request snapshots, file reads at a pinned revision, review execution and evidence, PR work selection, fix and new-PR delivery, and the journaled delivery of pushes and PRs (write-ahead stages, verification, reconciliation, completion records). | `pr_snapshot_tool.py`, `pr_review_execution.py`, `delivery_journal.py`, `new_pr_delivery.py` |
| [`usage/`](usage/) | 7 | Token usage and cost accounting, context-size policy, and execution budget guidance. | `_usage.py`, `usage_call_ledger.py`, `cost_policy.py` |
| [`subagents/`](subagents/) | 26 | The `Task` and `AwaitShell` tools: named subagent profiles (`explore`, `shell`, `general`, `best_of_n`), isolated worktrees, receipts and background delivery. | `__init__.py`, `runner.py`, `registry.py` |
| [`reminders/`](reminders/) | 2 | Short reminders recomputed each turn from session state and prepended to the system prompt; never stored in history. | `__init__.py` |
| [`system_prompt/`](system_prompt/) | 1 | The core system prompt (`core.py`) plus mode and response-format modules in `modules/`. | `__init__.py`, `core.py` |

The subpackages depend on each other in both directions; for example `turn/`
drives `tools/`, and `tools/` reads `objective/` state. Many imports are
deferred into functions so these modules can load without import cycles.
