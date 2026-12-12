# Adding a model-facing tool

A tool is a JSON schema the model sees, a dispatch branch that runs it, and a
few classification tables that decide whether it is read-only, which pack it
belongs to, and whether the editor can run it. This page follows the existing
`Glob` tool through each step. `Glob` is read-only and is executed either by
the backend or by the editor, so it touches every layer a new tool may need.

Read [`ARCHITECTURE.md`](ARCHITECTURE.md) ("Tools and execution boundary")
first. Before adding a tool, check that an existing tool or a skill cannot do
the job: the project keeps tools focused and few (see [`AGENTS.md`](../AGENTS.md)).

## The path of one call

1. `agentic/tools/tool_schema.py` `_tools_for_state` picks the schemas sent to the
   model for this iteration.
2. The model returns a function call. `agentic/turn/turn_loop.py` validates the
   arguments against the schema it sent
   (`agentic/tools/tool_argument_admission.py`).
3. The batch goes through `agentic/tools/tool_batch_entry.py` `execute_tool_batch`
   (policy check, result fencing) into `agentic/tools/tool_batch.py`.
4. If the editor is the executor, the call is published to it through
   `src/tars/server/remote_tool_inbox.py` and the turn waits in
   `agentic/tools/remote_tool_bridge.py`. Otherwise `agentic/tools/tool_batch_local.py`
   calls `agentic/tools/tool_runtime.py` `_execute_single_tool`, which calls
   `agentic/tools/tool_dispatch.py` `execute_tool`.
5. The result returns to the same turn loop as evidence.

All `agentic/` paths below are under `src/tars/`.

## Step 1: define the schema

Add a definition to the list that matches the tool's area:

| File | Tools |
| --- | --- |
| `agentic/tools/tool_definitions_workspace.py` | Shell, files, search, pull requests, subagents. |
| `agentic/tools/tool_definitions_session.py` | Project context, todos, questions, MCP, usage, mode. |
| `agentic/tools/tool_definitions_browser.py` | Browser tools. |

A tool with a large schema can live in its own module (for example
`agentic/pull_requests/pr_work_tool_schema.py`) and be added to `TOOL_DEFINITIONS` in
`agentic/tools/tool_definitions.py`. `Glob` is defined in
`tool_definitions_workspace.py`:

```python
{
    "type": "function",
    "function": {
        "name": "Glob",
        "description": "Find file paths by glob.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern, e.g. '**/*.py'"},
                "path": {"type": "string", "description": "Base directory to search from"},
                "timeout_class": TIMEOUT_CLASS_PROPERTY,
                "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
            },
            "required": ["pattern"],
        },
    },
},
```

Rules:

- Keep the description to one short sentence. Every schema is billed on every
  model step.
- Append rather than reorder. List order is part of the serialized schema and
  affects prompt caching. `tool_definitions.py` converts each entry for the
  Responses API, sorts keys, and sets `additionalProperties: false`.
- Add `timeout_class`/`timeout_seconds` from `agentic/tools/tool_timeout.py` if the
  tool can run for a while.
- Make every decision the model must make a typed argument. Do not parse it
  out of free text later.

## Step 2: choose core or a pack

`agentic/tools/tool_schema.py` decides when the schema is sent:

- **Core** tools are always sent. A tool is core when it is not in any pack
  set. `Glob` is core.
- **Pack** tools are sent only after the model calls `RequestToolPack`. Add the
  name to one of `_EDITING_TOOLS`, `_PLANNING_TOOLS`, `_WEB_TOOLS`,
  `_PROJECT_TOOLS`, `_BROWSER_TOOLS`, `_MEDIA_TOOLS` or `_MCP_TOOLS`, and to
  the matching branch of `_tool_schema_pack_for_name`. The pack descriptions
  are in `_TOOL_PACK_CATALOG`.

`tool_definitions.py` has a parallel set of names (`_WEB_TOOL_NAMES`,
`_BROWSER_TOOL_NAMES`, and so on) used only to order schemas. Keep it in step.

If the tool may be used before the turn has an executable step (a pure
observation), add it to `OBSERVATION_TOOLS` in `agentic/objective/objective_runtime.py`.
`Glob` is in `REVIEW_OBSERVATION_TOOLS`, so it is also allowed during
pull-request reviews. Leave mutating tools out.

## Step 3: implement and dispatch

Put the implementation in a focused module and add a branch to
`execute_tool` in `agentic/tools/tool_dispatch.py`. For `Glob`:

```python
if name == "Glob":
    return _exec_glob(args["pattern"], cwd, args.get("path"))
```

`_exec_glob` is in `agentic/workspace/search_tools.py`. Return a string. Start the
result with `BLOCKED:` when nothing ran and `ERROR:` when it failed; evidence
code treats those prefixes as failures (`_TEXT_FAILURE` in
`agentic/evidence/invocation_outcome.py`). Let unexpected exceptions
propagate: `_execute_single_tool` turns them into an `ERROR:` result and logs
them.

`execute_tool` runs `policy_block` before your branch, so do not add a second
approval check inside the tool.

Some tools run on the backend even when the editor is the executor, because
they read backend state (`ReadSkill`, `RequestToolPack`, `Task`, the objective
tools, and others). They are listed in `_execute_tool_batch_impl` in
`agentic/tools/tool_batch.py`. Add a new backend-only tool there.

## Step 4: classify for execution policy and approval

`src/tars/execution_policy.py` applies the operator policy
([`execution_permissions.md`](execution_permissions.md)):

- Add a read-only tool to `_READ_TOOLS`. The operator policy is opt-in; when it
  is set to allowlist mode, a tool outside that set needs exact user approval
  or is denied. `Glob` is listed, and `invocation()`
  also rejects a `Glob` pattern containing a `..` segment.
- Add a tool that can change files or external state to `FILE_MUTATING_TOOLS`
  or `MUTATING_TOOLS` in `agentic/tools/tool_mutation.py`. The execution budget,
  mixed-mutation batch check and read-revision tracking use these sets.

Approval is a typed tool argument, never inferred from command text. `Shell`
has a required boolean `approval_required`; the model sets it, and
`policy_block` and `admission` read only that boolean plus the operator policy.
If a new tool can need approval, give it a typed argument in the same way.
Approval requests are published by `agentic/turn/turn_tool_approval.py` and resumed
by `agentic/turn/approval_batch_execution.py` and `src/tars/execution_approval.py`.
When you trace an approved call, follow the same grant through server
admission, the remote descriptor, and the executor; do not add a second veto
(`AGENTS.md`, "Working rules").

## Step 5: let the editor run it (if it should)

Skip this step for backend-only tools. `tars-chat/src/` below means
`tars-code/overlay/extensions/tars-chat/src/`.

1. **Inventory.** Add the name to `REMOTE_EXECUTOR_TOOLS` in
   `src/tars/remote_execution_capabilities.py`. The editor sends the tools it
   supports in the `X-Tars-Remote-Tools` header; the list is in
   `tars-chat/src/extensionConnection.ts` and must
   be a subset of `REMOTE_EXECUTOR_TOOLS`, or the server rejects the request.
   `_executor_available_tools` in `tool_schema.py` hides a tool the connected
   editor did not declare. If a backend tool really needs another remote
   capability, map it in `required_remote_tool`.
2. **Timeout.** Add a default to `REMOTE_TOOL_DEFAULT_TIMEOUTS_S` in
   `agentic/tools/tool_timeout.py` (`Glob`: 45 s), and the matching entry in
   `tars-chat/src/remoteToolExecutionWatchdog.ts`.
3. **Lease and descriptor.** No per-tool code is needed. The editor claims a
   lease for each call (`POST /api/tool-execution-leases`,
   `src/tars/server/remote_tool_lease.py`). When an operator policy is
   configured, the lease carries an execution descriptor built from the
   policy's frozen invocation (`remote_execution_descriptor` in
   `src/tars/server/repository_context.py`).
4. **Executor leaf.** Add a `case` to the switch in
   `tars-chat/src/toolExecutor.ts` and implement it. `Glob` calls `toolGlob`,
   which rejects absolute patterns and `..`, and caps results.
5. **Editor policy.** If the tool is read-only, add it to `READ_TOOLS` in
   `tars-chat/src/executionPolicy.ts`, which mirrors `_READ_TOOLS` on the
   server.
6. **Progress label (optional).** `_progress_label` in `agentic/tools/tool_runtime.py`
   and `toolProgressLabel` in `toolExecutor.ts` produce the one-line status
   shown while the tool runs.

The result schema the editor must return is in
[`remote-executor-contract.md`](remote-executor-contract.md).

## Step 6: optional tuning tables

Add entries only when the default is wrong:

- `_TOOL_RESULT_LIMITS` in `agentic/tools/tool_runtime.py`: characters kept for the
  model (default 6000; `Glob` 8000). Longer output is saved under
  `.tars/tool-results/` and the model is told where to read the rest.
- `_DEDUP_HARD_LIMITS` in `agentic/tools/tool_dedup.py`: blocks identical repeat
  searches (`Glob`, `Grep`, `SemanticSearch`).
- Subagents have their own tool lists in `agentic/workspace/explore_tool.py`,
  `agentic/subagents/shell.py` and `agentic/subagents/general.py`.

## Tests that cover tool contracts

Add a test only if it guards real behavior (see `AGENTS.md`). Existing
coverage:

| Test | Covers |
| --- | --- |
| `tests/test_execution_policy.py` | Policy matrix for read and mutating tools, read-only command grammar, approval tampering. |
| `tests/test_shell_approval_decision.py` | The typed `approval_required` decision and its binding to the exact call and descriptor. |
| `tests/test_remote_shell_approval_receipts.py` | Non-execution receipts for blocked remote shell calls. |
| `tests/test_remote_dispatch_smoke.py` | Remote dispatch deadlines and restoring a pending remote result from a checkpoint. |
| `tests/test_objective_tool.py` | `UpdateObjectiveTree` dispatch and when its schema is advertised. |
| `tests/test_session_export_import.py` | Session export/import: prompt opt-in and selected-turn evidence. |

On the editor side, see `executionPolicy.test.ts`,
`remoteToolExecutionController.test.ts`, `remoteToolCoordinator.test.ts` and
`streamToolExecution.test.ts` in `tars-code/overlay/extensions/tars-chat/src/`.

## Checklist

- [ ] Schema added; description short; decisions are typed arguments.
- [ ] Core or pack chosen in `tool_schema.py` (and `tool_definitions.py` ordering).
- [ ] Observation tool? Added to `OBSERVATION_TOOLS`.
- [ ] Dispatch branch in `tool_dispatch.py`; failures start with `BLOCKED:` or `ERROR:`.
- [ ] `_READ_TOOLS` or `tool_mutation.py` updated.
- [ ] Editor-executed? Inventory on both sides, timeout, `toolExecutor.ts` case, `READ_TOOLS` in `executionPolicy.ts`.
- [ ] Backend-only in remote mode? Listed in `tool_batch.py`.
