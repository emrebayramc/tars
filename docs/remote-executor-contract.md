# Remote Executor Result Contract

Remote chat/turn clients declare both headers before turn admission:

```text
X-Tool-Execution: remote
X-Tars-Tool-Result-Schema: 1
```

Version 1 requires each Shell completion in `/api/tool-results` to include:

```json
{
  "tool_call_id": "the-admitted-call-id",
  "content": "bounded stdout/stderr",
  "shell_execution": {
    "state": "exited",
    "code": 0,
    "output_truncated": false
  }
}
```

An executor must derive these fields from the actual process, never from output
text. `exited` requires an integer code; `timed_out`, `unknown`, and
`not_executed` have a null code. `output_truncated` describes executor omissions,
not the backend's later context projection. A local timeout does not establish
that external work stopped.

Only execute the backend-admitted call under an owned lease and the exact applicable descriptor,
repository scope, and policy. A granted approved call must not receive a second
command-text-derived veto in the leaf.

Clients lacking the declaration are rejected before a new remote turn starts.
The desktop app and custom executors must be updated alongside the backend. Existing
result callbacks remain accepted and retained even if their metadata is
malformed: losing evidence after an operation ran would invite duplicate effects.
Such results remain unconfirmed and expose a protocol diagnostic. Reading the
same archived output cannot recover metadata never supplied by its executor.

## In-Turn Messages

An accepted message during a remote wait invokes a read-only response from the
same primary model on the existing turn thread. Its text is visible commentary
and its provider request participates in the normal capture and usage ledger.
It does not execute tools, change objectives, release leases, fabricate results,
or publish a terminal completion. The operation's original timeout still applies.
The response is retained with its steering-message identity for replay/recovery.
Missing client-owned model credentials defer the reply without consuming its
steering messages or abandoning pending tool callbacks. Results that arrive
during a synchronous reply are consumed before checking the observation deadline.
Streamed and completed response messages retain their provider message identities,
so reconciliation does not append a second copy of already-visible commentary.
An accepted steering snapshot is bound before provider dispatch, including
non-streaming recovery. Read-only replies acknowledge their messages only after
authority validation and visible publication; superseded or incomplete replies
do not consume a question. Wait callbacks and model requests retain their
originating turn token, so cancelled work cannot publish into a replacement turn.

Live commentary carries its source-message anchor through chat, watch, and
approval SSE. Each emitted batch uses a snapshot, so concurrently appended
chunks do not advance its cursor without being sent. The UI places replies
alongside their source even when a newer question
has arrived or the source question's local acknowledgement arrives late.
Accepted replies are copied into terminal history extras for later-turn context
and the existing session-summary path, without changing the final answer text.

The backend reports elapsed wait time; the desktop app reports local process duration,
output activity, and timeout without copying potentially sensitive stdout into
diagnostic logs. Actual output remains in the existing terminal and result path.

## Continuations

`next_action_kind=wait` records a follow-up whose prerequisite has not occurred.
Its condition belongs in `next_action_prerequisite`. The answer remains visible,
but the UI does not create a Run button and selected-action admission rejects it.
This neither schedules a task nor prevents a new explicit user request.
The live SSE projection preserves the same waiting action as saved history.
Chat and watch terminal events share `LiveTurnDonePayload`; saved history uses
the same `NextActionPayload` definition rather than a separate kind union.
