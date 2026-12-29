# Execution contract

The execution contract of the main turn loop: who owns each stage, when a turn
stops, in-turn steering, processes, invocation identity and file ownership.
There is no reviewer, intent classifier or autonomous continuation mode.

## Stage owners

- `server/turn_admission.py` owns the session lock, concurrency slot and
  executor until the background completion task takes over. Streaming,
  non-streaming and queued turns share this boundary. Request JSON is
  validated before locking.
- Shell execution checks the exact execution policy at the leaf, then runs its
  authenticated argv with the agreed timeout. Command text never decides
  approval.
- Objective results share a fresh tree snapshot within each acceptance
  boundary. Dispatch, post-execution and evidence publication are separate
  checks; no snapshot is cached across model calls or tool effects.
- Modules import their dependencies directly from the owning module; package
  `__init__.py` files do not re-export helpers. Subagent runners load at
  dispatch, independently of tool-schema construction.
- `runtime_context.py` owns disposable turn scratch and live stream callbacks.
  New turns discard them; copied candidate state gets its own scratch.
- Answer rendering does not depend on optional terminal control metadata.
  Invalid metadata is recorded as unclassified without discarding a usable
  answer, inventing a continuation or changing the user's message.

## When a turn stops

The model ends a step with `working`, `completed`, `needs_input` or `blocked`.
`working` publishes visible progress and continues the same turn. There is no
fixed time or iteration cutoff and no generated terminal answer or next
action: elapsed time and call count do not prove convergence or completion.
Older saved `checkpoint` outcomes and continuation receipts stay readable.

A turn has no overall deadline. Individual model and tool deadlines,
cancellation, execution policy and subagent limits still apply. A tool's own
timeout is not reported as the turn deadline.

The primary model chooses useful work from observed results, revises
unsuccessful approaches and establishes the requested outcome. TARS does not
claim convergence independently of the model.

## User steering

A message sent during a turn carries a stable client message ID. The session
journal commits it before the API acknowledges it. It stays in the original
turn and in conversation history; a retry with the same ID cannot add a second
message or different content.

Full replay includes the current turn's messages; a chained request sends only
messages not yet submitted successfully. Steering that arrives during inference
gets a fresh model step before the old response can drive further work. Quotes
in steering can support scope changes through the primary planning tools,
with source IDs distinct from the original user record.

Terminal publication, approval preparation and question preparation share an
admission boundary with message acceptance. Pending steering returns to the
model before a pause is prepared; messages after that boundary are rejected.
Steering is never turned into an unrelated new turn.

Each provider request carries its own steering receipt, and only a successful
request acknowledges delivery. A provider failure after attempting accepted
messages does not claim delivery; a newly accepted message gets its own model
attempt first.

## Processes

Local Shell processes are owned by their originating turn token. Cancellation
and supersession terminate the process, then kill it if needed. Receipts
distinguish not executed, running, exited, cancelled, timed out and unknown.

The cancellation API reports the request separately from observed termination.
A leader exiting or closing its pipes does not skip the kill for its remaining
process group. External work started by a process may continue. There are no
restartable jobs, interactive stdin or persistent process supervisor.

## Invocation identity

Distinct call IDs stay distinct even when tool names and arguments match.
Duplicate occurrences of one ID are collapsed only when their arguments agree;
conflicting reuse is rejected before the batch runs. Remote operation journals
and leases govern remote replay, and a missing remote callback is never filled
from another invocation's result.

## File ownership

Bulk edits and ordinary writes capture a local baseline, compare it before
replacing, and remember what they wrote. Bulk rollback restores only files that
still match TARS's written version. Creates do not overwrite a file that
appeared concurrently; deletes keep an original copy. Conflict checks compare
bytes, so non-UTF-8 replacements take the same path, and encoding failures roll
back earlier writes. Text that is not UTF-8 is read as Windows-1252 and written
back the same way, so its other bytes stay as they were. An edit with a character
that the encoding lacks is refused.

Overlapping TARS file tools share process-local path locks. External editors
and other processes do not take those locks. The checks are optimistic: not
filesystem compare-and-swap, OS isolation or a crash-atomic multi-file
transaction.

## Workflow choice

TARS has no domain-specific tool vetoes or fixed repeated-command limits.
Guidance for external tools lives in the optional `external_tool_access`
skill. Operator permissions, exact approvals, workspace boundaries and real
tool limits still apply.
