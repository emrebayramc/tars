# Primary-Agent Execution

## Authority

Live turns enter through `record_primary_user_turn`. The authenticated user
record is admitted without an LLM intent classifier, and an optional request
cursor is selected atomically. Its source is the original interpretation
record, not a generated summary. Long requests use a source reference instead
of duplicating their full contents in node outcomes and criteria.

The working model interprets the request and refines its plan through visible
tools. Goal descriptions, summaries, and historical blocked work are context,
not independent permission gates. Selected modes and executor policy remain
binding. A successful delivery is a milestone, not the end of an authorized
review/fix cycle.

With Objective Tree storage, `record_primary_user_turn` hands the exact user
record to `intake_objective_turn`, which commits the admission receipt; it does
not classify the request. Restart recovery reconstructs primary admission from
the exact user record and selected-action evidence.

The first user-record operation stores a validated `request_admission=primary`
checkpoint marker. The authenticated user record carries that marker before
any objective write, including the first journal write. Recovery and explicit
retry use that provenance even when the request cursor was never committed.
An ambiguous attempted write without a receipt still cannot be replayed.
Legacy records remain readable without
adding fields to the version-1 state schema.

## Restrictions

Before editing or completing a request, the primary model uses
`set_user_constraints` to declare
applicable restrictions by exact source quote. This is a visible planning
operation, not an independent semantic reviewer. Read-only investigation can
start before that declaration. Exact approved invocations keep their grant.
Plan and Investigate expose only this source-restriction action, not other tree
mutations. Operator policy still applies, and recording restrictions never
grants workspace execution.
Planning-only controls are not executable invocations and do not require an
execution approval under an admitting operator policy. Explicit deny and
invalid operator bindings still reject them. Mixed planning/execution batches
are rejected rather than offered for approval.

Restrictions have explicit scope:

- `session`: retained when the user starts another goal.
- `objective`: retained for new work under the same overall goal.
- `turn`: limited to the current request. A new request expires it; an explicit
  continuation choice or approved invocation retains the original scope.

Plain referential continuations are interpreted by the primary model from the
recorded conversation. It must retain still-applicable restrictions when
declaring that resumed work's scope.

Source IDs are `current`, `user-request:<turn_uid>`, projected instruction IDs, or the
revision-bound legacy alias `prior:<index>`. Aliases are resolved to stable
source identities before persistence. Quotes must match their source exactly;
unknown sources and blank quotes are rejected. Lasting restrictions cannot
silently disappear: retirement includes their IDs and a supporting quote from
the current user record. Shortening a restriction's lifetime requires that same
explicit retirement, even when the replacement uses an identical quote.
Exact historical reads include instruction IDs so retirement needs no
model-generated identifier. Re-selecting a prior alias preserves its original
canonical source identity.
Authenticated user sources whose objective record never committed remain
available by source ID and bounded excerpt. Full text is read on demand, not
copied into the scope cache.

Legacy instruction summaries remain accessible with their provenance. They
are not all copied into each new node as current work. Instruction history is
a delta chain of source references; a missing or cyclic lineage is an error.
Scope records are validated on publication and inheritance.

## Planning and History

The automatic request cursor is optional provenance, not another required
deliverable. Actual work steps created by the primary model retain normal
criteria and evidence-backed completion.

The default task panel and model projection show current work and relevant
ancestry. Historical work is retained, counted, and available through
`ListObjectiveWork`; `scope=session` lists earlier roots without changing
focus. Omitted work is not marked completed or cancelled.
Current checklist selection is identified by its committed receipt, not by
when selected nodes were created. The current tree includes relevant ancestry
independently of the 32-item checklist cap, and that cap does not classify
current work as historical. The active step is prioritized in the checklist.
The task list sent to clients leaves out the goal when it has steps; the goal is
sent as `main_objective` and stays in the tree.

Source scope is refreshed alongside the tree projection on every model
iteration. A scope change cannot leave the initial instruction bundle active.
Applied planning operations are reconstructed from their exact committed
receipt, not reinterpreted against later state.

## Delegation

Workers inherit one resolved model/provider path, their exact workspace and
policy, and a frozen minimal user-scope snapshot. Missing model configuration
is reported before allocation or a running-task announcement. Explicit model
selection is never redirected to a different provider.

The worker's own `TodoWrite` plan is local. Its callable surface is the
advertised delegated tool set; it cannot rewrite the parent's goal through
an unadvertised tool. User restrictions are included in its instructions,
not merely stored in its state. Explicit continuation refreshes the scope
and identifies retired user restrictions without dropping independent
assignment limits.

Primary worker authority is tied to the unchanged user record, mode,
repository, operator-policy revision, and applicable quoted restrictions.
Parent planning-only revisions do not revoke that authority. Changed user
scope, policy, or a closed assigned goal does.
Primary model origins require that same authority equality even when the
objective revision has not changed.

An older planning-revision observation can remain useful context when
authority is unchanged. That does not change its original revision or turn.
Delegated observations do not automatically register parent acceptance
records. The parent verifies integrated artifacts before claiming completion.

## Approvals

Approval transitions retain their original call IDs, normalized arguments,
repository, policy revision, and worker epoch proof. A primary approval
record does not replace focus or relax the original turn restrictions.

After the operator-policy grant is validated, goal-bookkeeping or a chat-mode
tool menu cannot veto that exact invocation. All policy, workspace, remote
descriptor, and executor-leaf checks still apply. The temporary execution
grant is cleared afterwards; it does not authorize later calls.
An approval or continuation preserves the prior declaration status; it cannot
turn an undeclared source scope into a declaration. Only the exact approved
batch may run before a still-required declaration.

## Outcomes and Telemetry

Tool-free model responses use an explicit status:

- `working`: visible progress; continue this turn.
- `completed`: the current user request is fulfilled.
- `needs_input`: the user must provide a decision or information.
- `blocked`: a concrete prerequisite or operation prevents progress.

The next action is optional. A useful answer is not rejected merely because
there is no next task. Providers that return unstructured text retain their
answer with an `unclassified` outcome rather than receiving fabricated
completion bookkeeping.

Execution events record admission, model start, the first admitted tool
receipt, working progress, terminal outcome, and configuration/protocol
failures. They are preserved in turn extras and returned by the turn logs
endpoint even when transcript events are unavailable. Turn closure, request
outcome, acceptance, push, merge, and deployment remain separate facts.
Answer length is not a success signal.

Request outcome counters are explicitly reported statuses, not proof that
artifacts are correct. Confirmed delivery and verified artifact events are
recorded separately.
