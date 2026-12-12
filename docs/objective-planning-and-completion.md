# Objective planning and completion

How the primary model corrects its own plan and restrictions, how completion
uses execution receipts, and how finished work leaves the active focus. Turn
admission and restriction scope are in
[`primary-agent-execution.md`](primary-agent-execution.md).

## The model repairs its own plan

The primary model owns the interpretation of its plan. A stored objective,
criterion or restriction is not a second instruction source above the user.
Correcting a planning mistake never requires the user to repeat a request or
grant permission.

- Turn admission records whether a request came directly from the user or from
  a selected assistant proposal, independently of the prompt-history window.
- Older sources resolve from retained user records, turn metadata and durable
  admission. Missing provenance stays unverified; it is never treated as a
  direct user request. `verified_source_kind` is shown next to the model's own
  classification, and `GetObjectiveConstraint(view=source)` returns the full
  originating request with bounded pagination.
- The model may reconcile a root or retire obsolete child work with a recorded
  `reason`. It may retire or narrow mistaken, expired or superseded restrictions
  by ID with a `retirement_reason`. Exact current quotes are accepted but not
  required for self-correction.
- New restrictions still quote exact user text. Extending a selected proposal's
  restriction beyond its work requires direct user authority.
- One revision-checked `UpdateObjectiveTree` call can combine restriction
  corrections, goal and criteria changes, work retirement and a replacement
  focus. Children are retired before parents. Completed, blocked or retired
  work may settle without a new executable step.
- Terminal `constraint_selection` and `work_selection` use one projected
  revision and one commit, including `working` responses.
- A mixed historical quote can be retired and replaced with only its
  applicable parts. Independent user limits in the same quote stay. Retained
  parts may keep or narrow their lifetime; extending a lifetime needs a current
  direct user quote.

This is planning authority, not execution authority. Tool approval, execution
policy, the user's selected mode, session ownership and evidence attribution
still apply. Retiring obsolete work never claims it was completed.

### How a combined update commits

`primary_contract_update` prepares each action, in request order, against an
isolated candidate using the pure reducer, then commits all mutations in one
checkpointed operation. It publishes no intermediate state and calls no other
model. The durable history holds the original full update.

Each focus action keeps its own restriction snapshot, so a later declaration
does not apply retroactively to earlier work. A work-local declaration made
after selecting task B belongs to B; one made before the selection stays with
the previous task. Redeclaring an existing work-local restriction reuses that
task's record ID. New-root declarations follow the same identity rules.
Retired children are already retired in the candidate used to evaluate their
parent's completion.

Recovery binds the recorded operation to the authenticated original tool
request and verifies its root scope and completion evidence without rerunning
the translator. Prepared operations keep their mutation list and expected
revision; the checkpoint's compare-and-swap decides whether to attempt or adopt
the commit. Recovery neither rebases operations nor repeats external work.
Request-intake checkpoints follow the same rule.

## Completion uses original receipts

A successful Shell receipt is an observation of what happened at its recorded
time. A later write, cleanup or unrelated query does not invalidate it. The
model judges whether it proves a criterion about past execution or whether a
claim about current state needs a newer observation.

Completion checks for successful structured execution and rejects failed,
unexecuted, ambiguous and foreign-root evidence. It keeps output hashes and
observation times. Read evidence keeps its file-revision check.

Completion resolves original call IDs from the retained receipt journal as well
as current-turn results. The replay chain is a context projection, not the
authority on whether a result exists, and replayed copies cannot override
original receipts. Completion never requires rerunning an operation just to
make its receipt addressable, for example a read-only preflight followed by a
report write, or an approved activation followed by independent verification.

## One producer for the evidence index

Only the final provider request assembler adds the evidence index. Full
replay, disabled chaining and provider handoff get a full index; chained
requests get deltas against the last snapshot the provider accepted. Failed
attempts do not advance that baseline.

The index holds observations and pending effects, not a reconstructed goal, a
pending task presented as the next step, or a required diagnosis phrase.
Provider handoff refers to the current instruction projection instead of
resending cached goals and restrictions, so the same plan is never sent twice
in one request.

## Settled work is not executable work

Completing, blocking or retiring the selected work commits its outcome and a
settled-work reference in the same operation. The root and other unfinished
work stay unchanged. The model may select a replacement in that update but
need not invent one. Terminal `work_selection` with `next_work=null` uses the
same operation.

The prompt and checklist keep the settled node with its completion evidence or
blocked state. New intake treats it as previous work, not active work to
resume. Execution admission still requires a selected executable step, and
clearing focus cannot abandon unsettled active work. Nothing marks the whole
objective complete automatically.

When new work starts after settlement, intake applies restrictions from the new
step's ancestry. Root-owned limits still apply; sibling work-local limits stay
with their work. Retiring an obsolete required child and completing its parent
can happen in one update; a still-required unfinished child blocks completion.
