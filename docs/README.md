# TARS documentation

Design notes for contributors. Setup and usage are in the
[root README](../README.md); repository rules are in [`AGENTS.md`](../AGENTS.md).

## Repository map

- `src/tars/agentic/`: turn loop, prompt, tools, replay.
- `src/tars/server/`: HTTP/session backend.
- `src/tars/skills/`: on-demand operational guidance.
- `tars-code/overlay/extensions/tars-chat/`: IDE integration.
- `mobile/android/`: experimental Android client for a self-hosted backend.
- `tests/`: focused regression coverage.

Local entry points are `./scripts/tars-text.sh` (terminal) and
`./scripts/tars-ui.sh` (desktop editor with a local backend). To reconstruct a
turn, start with `GET /api/sessions/export/<session_id>`; use `/api/state` or
the watch endpoint for live state. Logs and local session files are secondary.

Project guidance for a workspace lives in `.tars/rules.md` and `.tars/skills/`.
The core prompt holds universal behavior only, skills hold procedures, and
these docs hold design. Do not duplicate guidance across those layers.

## Start here

| Document | What it covers |
| --- | --- |
| [`local_development.md`](local_development.md) | Running the backend, terminal client and editor locally with one model key; checks; where local state is written. |
| [`glossary.md`](glossary.md) | Short definitions of the terms used in the code (turn, Objective Tree, fence, receipt, lease, skill, and more). |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | The implemented system: entry points, turn loop, tools, Objective Tree, storage, interfaces. |
| [`agentic/README.md`](../src/tars/agentic/README.md) | Map of the `src/tars/agentic/` subpackages, with the modules to open first. |
| [`tars_behavior_change.md`](tars_behavior_change.md) | Policy for changing prompt, routing, runtime, tool, mode, replay, or memory behavior, and the active decisions with rollback risk. |

## Execution and permissions

| Document | What it covers |
| --- | --- |
| [`adding_a_tool.md`](adding_a_tool.md) | End-to-end steps to add a model-facing tool, traced through `Glob`: schema, pack, dispatch, policy, editor executor, tests. |
| [`execution_permissions.md`](execution_permissions.md) | Model-requested approval (`approval_required`), the opt-in operator execution policy (`TARS_EXECUTION_POLICY`), allowlists, and approvals. |
| [`execution-contract.md`](execution-contract.md) | Main-loop execution contract: stage owners, stopping conditions, in-turn steering, process, invocation, and file ownership. |
| [`remote-executor-contract.md`](remote-executor-contract.md) | Result schema a remote tool executor must return, in-turn messages during remote waits, and wait continuations. |

## Planning, completion, and terminal responses

| Document | What it covers |
| --- | --- |
| [`primary-agent-execution.md`](primary-agent-execution.md) | Primary-agent authority: turn admission, restrictions and their scope, delegation, approvals, outcomes. |
| [`objective-planning-and-completion.md`](objective-planning-and-completion.md) | How the primary model corrects its own plan, how receipts prove completion, where the evidence index is built, and how finished work leaves focus. |
| [`terminal-publication.md`](terminal-publication.md) | Parsing and publishing terminal decisions, message boundaries, and control failures. |
| [`qwen_terminal_contract.md`](qwen_terminal_contract.md) | Why Qwen and local-model terminal decisions use function-call arguments instead of structured text. |

## Sessions and context

| Document | What it covers |
| --- | --- |
| [`session_state_internals.md`](session_state_internals.md) | Checkpoint journals, startup recovery, and revision-aware evidence replay. |
| [`session-watch-follow.md`](session-watch-follow.md) | The `watch?follow=1` SSE protocol the editor uses to follow a conversation across turns. |
| [`project-context-notes.md`](project-context-notes.md) | Read/write contract for saved project notes and why they are reference evidence, not instructions. |
| [`model_routing_and_cost_policy.md`](model_routing_and_cost_policy.md) | Turn routing, tool-surface and instruction budgets, context size, response chaining (`TARS_RESPONSES_CHAINING_MODE`), usage and cost estimates. |

## Clients and release

| Document | What it covers |
| --- | --- |
| [`HEADLESS_SLACK_CLIENT.md`](HEADLESS_SLACK_CLIENT.md) | Running TARS as a Slack bot without the editor. |
| [`DISTRIBUTION.md`](DISTRIBUTION.md) | Building the Python package and publishing desktop builds as GitHub Releases. |
| [`ROADMAP.md`](ROADMAP.md) | Model-provider support: what works today (OpenAI-family, QwenCloud, Anthropic, local models) and what remains. |
