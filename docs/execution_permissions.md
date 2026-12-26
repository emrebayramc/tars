# Execution permissions

Three things decide whether a tool call runs without asking:

- The model's typed `approval_required` argument on every `Shell` call.
- Whether the call changes files outside the open project, described below.
- An optional operator policy, `TARS_EXECUTION_POLICY`, described below.

None of them is an OS sandbox or filesystem isolation.

## Model-requested approval

`Shell` requires a boolean `approval_required` argument
(`src/tars/agentic/tools/tool_definitions_workspace.py`). The model sets it to
`true` for commands that should not run without the user's consent. TARS never
infers this from the command text. A `true` call is not executed; the turn
publishes an approval request, and the command runs only after the user
approves that exact call. A non-boolean value is rejected. Operator policy can
still require approval or deny a command the model marked `false`
(`policy_block` in `src/tars/execution_policy.py`).

## Changes outside the project

TARS asks before it changes files outside the open project
(`src/tars/agentic/workspace/outside_project.py`). The project is its folder, the
Git repository that holds it, and that repository's registered worktrees, but not
Git's own `.git` folder. Temporary
folders do not count as outside, unless the project itself is in one.

- File tools (`Write`, `MultiFileBulkStrReplace`, `Delete` and generated media) name
  their files, so TARS checks the exact path after following links.
- `Shell` commands declare the folders they change in `changes_outside_project`. TARS
  does not read this from the command text, so a command that the model declares
  wrongly is not caught.

**Always allow** approves the request and stops asking for that folder, or for the
whole repository when the file is in one. If the folder also holds your home folder or
the open project, only that file is allowed, or the choice is not offered. The list is kept per user in
`~/.tars/allowed_folders.json` on the server, and Settings can remove entries. In the
terminal client, type `/always`. Subagents cannot ask, so their call is refused and the
main agent has to make it.

When the app runs the tools for a server on another computer, it refuses file edits
outside the project, and declared `Shell` changes ask every time. With an operator policy
(`TARS_EXECUTION_POLICY`), that policy decides instead.

## Operator policy

Without a launch policy, TARS runs tool calls as before (legacy execution),
apart from model-requested approvals. The operator policy applies to local
`Shell` commands only on POSIX systems: its plans carry POSIX argv, so on
Windows it blocks local `Shell` commands instead of running them.

### Operator launch configuration

Set `TARS_EXECUTION_POLICY` in the environment of the operator-launched backend and
the desktop app, before either starts. The value is a strict JSON object with
exactly two literal, non-escaped keys:

```sh
TARS_EXECUTION_POLICY='{"security":"allowlist","ask":"on-miss"}' tars serve
```

Do not enable this through workspace `.env`, workspace settings, model arguments,
SSE messages, or saved session data. Policy is captured before runtime imports,
workspace dotenv and plugins (`~/.tars/plugins`; workspace `.tars/plugins` load only
with `TARS_ALLOW_WORKSPACE_PLUGINS=1`). Changes require restarting the backend and the desktop app.
Unset the variable and restart both to return to legacy behavior. Backend reload
children carry `TARS_EXECUTION_POLICY_STARTUP`, an internal startup envelope that
also preserves explicit absence; operators should not configure this transport.
Malformed explicit configuration, duplicate/escaped keys, unknown values or fields
fail closed. The desktop app and backend must agree on the policy revision.

| Security | Ask | Admission |
| --- | --- | --- |
| `deny` | any | Never execute |
| `allowlist` | `off` | Small positive read grammar only; misses denied |
| `allowlist` | `on-miss` | Grammar matches run; misses request exact approval |
| `allowlist` | `always` | Every otherwise eligible invocation needs exact approval |
| `full` | `off` / `on-miss` | Valid invocations run, independent hard denials remain |
| `full` | `always` | Exact approval for each otherwise eligible invocation |

## Execution and approval

Auto-admitted Shell commands use pinned direct argv, a minimal deterministic
`tars-minimal-v1` environment, no shell startup files, canonical root-confined path
operands, and at most 30 seconds. The deliberately small grammar supports `pwd`
(with optional `-P`), selected `ls` flags (`-a`, `-l`, `-la`, `-al`, `-1`),
`head`/`tail -n N` for 1–200 lines and at most four files, and exact Git status,
branch/root inspection and bounded one-line log forms. Git disables pager,
fsmonitor, hooks, signature-helper and external diff execution. This is not
executable-name matching: unknown flags, compound syntax, redirects, substitutions,
interpreters and wrappers are not auto-read-only. Auto-admitted Git requires cwd to equal the selected root
and a real nonsymlink `.git` directory there. It pins both Git directory and
worktree to that root, ignoring config-controlled `core.worktree`. Linked-worktree
`.git` files and nested cwd Git inspection are not in the auto-admission catalog.

Exact approval binds the original provider call ID, complete deep-frozen arguments,
origin session/turn/epoch, scope, canonical cwd/root, executable/argv, timeout,
environment profile and policy revision. Approved Shell uses `/bin/sh -c` and the
same pinned environment; late timeout enlargement and new environment inputs are
not allowed. Cancellation, changed intent, changed context, manifest tampering or
stale turns invalidate authority. Children inherit restrictions, never parent
execution grants, even when objective storage is disabled. Successful approval
publication and normal completion cleanup hand off only the exact frozen pending
request. The next authenticated explicit approval binds it to that immediate
approval turn's new token; this is not general token normalization. Stale, altered,
cancelled or unpublished requests cannot use that handoff.

Generated Checkout and delivery commands, including Task worktree allocation,
and backend ReadLints project execution currently return a nonretryable
exact-future-approval-required block before any operation under an opted-in policy.
They do not replay an outer delivery to seek broader approval. Local Glob uses
Python traversal; opted-in backend Grep uses the Python read fallback rather than
a PATH-resolved subprocess. The desktop app rejects unsupported restrictive Grep, linter,
provider, MCP, browser and semantic-search execution instead of running an unbound
subprocess. Unknown non-read tool kinds are not automatically admitted by the read
catalog. This initial opt-in boundary intentionally supports fewer tools than
legacy execution.

## Remote execution in the desktop app

`GET /api/execution-policy` returns operator policy metadata and authenticated owner.
The desktop app first hydrates/creates its owned session and registers an actual local root
mapping with `POST /api/repositories/executor-context` before submitting chat.
Watching a session or redelivering a result does not register an executor.
Registration binds session, visible session, executor ID, repository
ID, canonical local root/cwd, `policy_revision` and capability
`tars-execution-v1`. Paths are opaque local strings on the server, not server
filesystem authority. Execution contexts belong to the visible session. Identical
context refresh keeps its epoch; changed
mapping revokes the old context and its pending, approved and published calls.
Revoked calls cannot acquire a first lease in the replacement cwd. Publication
identity tombstones remain: an already-published provider call ID cannot be rebound
to changed arguments or a later turn, even after a mapping change. New work needs
a fresh provider call ID and, where required, fresh exact approval.

Configured-policy calls require an unexpired registered context before backend
progress, dispatch journal or outbox publication. The authenticated tool lease
returns the authoritative frozen descriptor with token and expiry; the desktop app executes
that descriptor, not mutable SSE arguments. It validates policy, owner/origin,
repository/root mapping, manifest digest and expiry before cache/log/operation
acceptance and again before delayed spawn. Renewal changes expiry only, not the
manifest. Missing descriptors are compatible only when policy is absent.

A receipt reader may obtain a delivery-only lease for the original mapping. It
cannot execute the call or replace the original executor. The callback requires
both the recorded descriptor identity and proof derived from the original lease.
Legacy receipts without that proof cannot be replayed under a configured policy.
Delivery is confirmed per call when the backend commits the result or identifies
an exact duplicate in that turn; an ignored callback is not confirmation.

Environment values and approval authority remain runtime-private; durable lease
metadata contains safe identity digests, not raw environment or approval grants.
Restarted restrictive work must acquire fresh authority; persisted flags cannot
restore grants. Runtime-verified nonexecuted policy receipts retain the original
call/output pairing for Responses replay, but are not accepted objective evidence,
dispatches or external execution receipts. Persisted status flags cannot grant
this exception or permission to execute. Existing response-chain IDs, result
fences, ownership and operation non-replay checks remain required.
