---
name: objective_workflow
description: Advanced Objective Tree reconciliation, evidence holds, delivery counts, and restriction scoping. Not needed for routine execution turns.
---

# Current Work

The latest user request is authoritative. Keep one delivery contract in the
existing objective tree: outcome, observable criteria, restrictions, selected
work, and evidence. Messages are not tasks. A retained step is context, not
authorization to ignore a correction.

Delegated workers keep their own local `TodoWrite` plan. They do not rewrite
the parent's tree or register its acceptance records. The parent verifies
their delivered artifacts before claiming completion.

- Basic plan edits are available through `UpdateObjectiveTree`; the `planning`
  pack adds goal reconciliation and advanced controls.
  Use the projected revision for mutations. In a mixed batch, objective updates
  commit first and the remaining tools are admitted under the resulting state.
  Update at meaningful milestones, not after every read. A revision
  conflict requires a fresh projection, not replay of an uncertain mutation.
  Use the returned committed revision; failed updates do not increment it.
- Refine a useful plan with concrete children and atomic criteria. Create
  pending children and focus the current one; focus activates it. Use
  `revise_node` to refine an unfinished child rather than creating a duplicate.
  Its reason records the decision and why the previous approach changed.
- Before benchmarking or tuning, use the focused root's criteria to carry the
  user-defined metric, comparison baseline, eligible data and cutoff, and pass
  threshold where specified. Retrieve the original definition if it is unclear;
  use `reconcile_root` to capture or correct it without replacing independent
  work. Keep it across follow-ups unless the user changes it. Score the incumbent
  and candidate under the same rules. Label any proxy as diagnostic evidence,
  not as proof of the agreed result. Compare the requested set with the scored
  set before claiming full coverage. Name missing or deferred cases separately;
  the existing benchmark is not the definition of what the user asked for.
- Preserve independent requested outcomes as separate unfinished children.
  A selected diagnostic or experiment does not settle an earlier UI or delivery
  gap. Inspect `other_unfinished` before proposing the next action; its items
  remain context, not authorization to exceed this turn's restrictions. Keep
  the gap visible until observed completion or an explicit superseding decision.
  If an experiment suggests replacing the user's chosen behavior, explain what
  would happen under each design and ask which to adopt. Do not present that
  change as the next implementation step.
- Choose actions from the remaining acceptance gap. For investigation, identify
  the concrete hypothesis and whether each favorable or unfavorable result
  advances a root criterion, resolves a prerequisite, rules out a viable
  approach, or changes delivery. Independent holds may remain; one action need
  not make the entire goal deliverable. Name the
  focused-root criterion in `next_action_impact` and retain a cumulative
  decision, including the reduced acceptance gap or a justified no-go; do not
  repeat a probe that cannot advance any remaining requirement.
  Carry forward rejected approaches, their reasons, and searched source coverage.
  Revisit them for changed evidence, a distinct unsearched source, or explicit
  user direction; another unspecified experiment is not a new hypothesis.
  Prefer an early representative end-to-end flow before widening coverage.
- When a requested step combines feasible work with validation conditional on
  an external prerequisite, split them into separate children. Attach the
  observation to the gated child and mark only that child blocked with its
  concrete unmet condition. A preferred benchmark environment or access method
  is not itself a prerequisite if another authorized path can answer the question.
  Finish feasible work independently. On a later
  continuation, use the committed blocker reason and current evidence; retry
  the gated work only when a fresh observation establishes that its condition
  changed. Otherwise report what remains without repeating the failed action.
- When offering a continuation conditional on an unmet observation, declare
  `next_action_prerequisite` in the terminal decision. A selected continuation
  carries that typed prerequisite and any recorded blocked outcome into the
  next turn; confirm changed conditions before repeating the gated action.
  Before proposing a future-date prerequisite, check whether already available
  evidence can answer the same decision without changing the user's restrictions.
  Do not make a newly proposed cohort or date a blocker when an eligible
  historical alternative exists.
- Investigate available code, data, and connected sources before labeling an
  evidence gap as user input. If the source cannot be verified, state the exact
  missing observation and the searches already tried. Do not ask the user to
  identify an owner or artifact that TARS can investigate itself; reserve
  input actions for a real decision, private information, or permission.
- You own the plan's interpretation. Use `reconcile_root` with a correction
  `reason` when its outcome or criteria no longer express the user's goal;
  a new user quote is not needed to repair your own mistake. Keep investigative
  steps subordinate to that goal. Preserve independent work. Retire obsolete
  children before their parents. Select replacement focus when continuing
  executable work; otherwise the retired step remains recorded as settled.
- `GetObjectiveConstraint` retrieves exact historical instruction text and its
  source; `view=source` retrieves the originating request when a quoted limit
  lacks context. A prior work stage is not a current demand. Retain still-applicable
  authorization, data, and side-effect restrictions.
- Use `set_user_constraints` only when restrictions need recording or changing.
  No empty declaration is required before editing. Terminal `constraint_selection`
  can record the same changes without another call. `current` addresses the
  latest authenticated user record. A
  `source_id` may also be a projected instruction ID or
  `user-request:<turn_uid>`; legacy catalogs also support `prior:<index>` at
  the projected revision. A file read is task evidence, not a user restriction
  or authorization source; follow relevant project guidance without promoting
  it into the user constraint ledger. Session restrictions survive new goals; objective
  restrictions stay with the current goal; turn restrictions stay with resumed
  work and expire when different work is selected. Explicit approvals preserve
  the original grant. New limits from a selected assistant proposal must use turn
  scope unless a current direct user quote supports a wider lifetime through
  `scope_source_quote`. Existing mis-scoped limits may be narrowed with explicit
  retirement; widening an existing restriction still needs that quote.
  A first declaration from an earlier direct user message can cite that original
  source; an optional matching scope quote does not make it a scope change.
  A historical quote cannot widen a recorded lifetime or revive a retired limit.
  Plan and Investigate allow this metadata-only declaration too; they do not
  allow other tree changes or workspace edits. Record session boundaries even
  when the requested deliverable is only an answer.
  Retire mistaken, expired or superseded restrictions by ID with a
  `retirement_reason` grounded in the user history. Use the admission's
  `verified_source_kind`, not an earlier model's source classification.
  A prior audit's no-change condition is not automatically a lasting prohibition.
  Split mixed instructions into their still-applicable exact quotes when needed.
  Preserve genuine user restrictions and execution-policy/approval boundaries;
  fixing a plan does not waive them. Shortening a restriction's lifetime uses
  the same explicit retirement, not a request for the user to repeat themselves.
  Do not turn work instructions into restrictions or add paraphrases.
- Combine restriction correction, root reconciliation, child revision or
  retirement, and replacement focus in one `UpdateObjectiveTree`. Terminal
  `constraint_selection` and `work_selection` also commit together using the
  same projected revision. State current restrictions without duplicate paraphrases.
  Actions run in order: select the target before declaring its work-local limits,
  and retire obsolete children before completing their parent. A declaration
  before a focus change belongs to the previously selected work.
- In primary-agent work, use `complete_node` with `evidence_by_criterion`, mapping
  every criterion to the actual observed tool-call IDs. The runtime checks the
  references and known execution failures; you judge whether the evidence proves
  the criterion. In terminal `work_selection`, select `evidence_kind: answer`
  with an empty `source_call_ids` list only when the final answer itself is
  the requested deliverable (such as a status explanation or plan). The selection
  updates the criterion type and binds the completed answer atomically; workspace
  changes and external outcomes remain `observation`. Skill loads and planning tools are
  not outcome evidence. A nonzero exit is not successful execution even when partial stdout looks useful.
  Cite a corrected, successful observation rather than its failed predecessor.
  A successful execution receipt records what happened then; later reports or
  independent checks do not erase it. For a current-state claim,
  check the affected dependency if it changed, not the original side effect.
  A file claiming a test passed is not an executed test. For an interactive
  workflow, define acceptance from the user's action to the observable final
  state, including downstream validation and persistence when they affect what
  the user sees. A successful upstream call or a fixture that already satisfies
  the failing validation is not evidence of that outcome. When validation is
  authorized, replay the reported failure input through the real entrypoint or
  the closest permitted representative path, and cite the resulting observation.
  Keep verification separate from sending, publishing, or other unrequested
  side effects. If no end-to-end observation is available, state what was checked
  and leave that evidence gap open. No second reviewer or user attestation is
  needed. Complete work and select its replacement atomically when continuing
  executable work. If the requested milestone is done or genuinely blocked,
  retain its settled outcome without inventing a successor. This does not
  complete unrelated root work. Select a concrete step before later execution.
  Terminal `work_selection` commits the same completion and replacement without
  another model call. Reuse recorded observations; do not rerun an audit merely
  to reconstruct completion state. An experiment can be completed with a
  negative result while the broader objective remains unfinished.
  Original `source_call_id` values are visible in tool results. No pin, lookup,
  or separate evidence-registration call is needed to cite those observations.
  Leave `work_selection` null when unchanged; an empty selection is also a no-op.
  Older non-primary adapters retain their acceptance-record protocol.
- Completion of a draft, diagnosis, or code change does not claim future
  deployment or user approval. Do not add those future stages as prerequisites
  for the requested artifact. When live activation is requested, first trace
  the selected artifact to the real publisher, serving route and refresh path
  as applicable. An offline scorer or merge does not establish that path.
  Record missing integration as separate work and do it when authorized; keep
  validation and live activation as distinct milestones.
- Assess the usable deliverable in `delivery_assessment`, separately from turn
  completion. Report the root deliverable even when the selected substep is
  complete. Keep `current_decision` cumulative and the remaining gap concrete.
  Before proposing another audit, fill `next_action_impact` with the remaining
  root gap at stake and favorable and unfavorable outcomes. Reducing that gap
  counts even while independent holds remain. If an extra measurement only
  increases confidence, disclose the limit and hand off the requested work.
  A completed bounded step need not close its parent or produce another offer.
  If claiming the whole deliverable, bind existing receipts to the root criteria.
- For exhausted evidence, record a `holds` update with the case ID, exact
  missing observation, attempted sources and date coverage, source call IDs,
  and what evidence would unblock it. An unavailable tool is missing coverage,
  not proof of absence. Stop that case's search unless there is a distinct
  source or changed evidence; finish the requested batch and identify what
  remains unreviewed. Use scope=case unless the prerequisite prevents all
  remaining authorized work. Reaffirm scope=root with the source coverage and
  why independent work and alternatives cannot advance before stopping the
  whole goal. A historic case hold or one tool error is not that evidence.
  Offer a useful unblocking action, even if it requires waiting, input, or
  approval. The user can explicitly revisit any case.
- Keep reviewed, held, proposed, approved and unreviewed counts distinct and
  scoped in `counts`; an unknown count is null, never an inferred zero.
  Resolving an evidence hold does not approve a proposal. Record useful access
  methods, artifact paths and hashes in `working_context`. Empty lists retain
  prior records; these are source-linked observations, not new permissions or
  proof of freshness. Page older records with `ListObjectiveWork(scope=delivery)`.
- A successful push is a milestone. Continue same-task review and correction
  when authorized; merge, deployment, and destructive operations keep their
  explicit approval requirements.
- When the requested outcome is verified, stop. Use no next action when none is
  useful; do not invent an adjacent project or make the user select feasible work
  already authorized in this turn. A completed substep is progress, not a new
  permission boundary. Report progress with `working` and continue the remaining
  authorized steps; do not end a turn because of elapsed time or iteration count.
  Declare execution_scope=goal when the user authorized pursuing the outcome
  across approaches, especially when asked to continue until success while
  they are away. A later direct instruction overrides a selected single-step
  proposal. A partial evidence gap does not revoke that authorization.
- If a control fails, trace its exact source and structural requirement.
  Use the projected node's criteria and revision when already present.
  `ListObjectiveWork(node_id=...)` retrieves omitted status, criteria and receipt.
  A fresh first page or exact lookup needs no revision; subsequent pages must
  carry the revision returned by the first page. Default `scope=current` prioritizes active,
  settled and current-turn changes; `scope=root` pages the whole focused root,
  and `scope=session` includes other roots. Do not repeatedly fetch page zero
  to find a known node.
  Use the diagnostic's expected/missing criterion IDs and exact source-call
  references; do not guess IDs, weaken evidence checks or repeat the underlying
  operation to repair bookkeeping. A terminal-node diagnostic preserves its
  recorded completion: reconcile the remaining user request without recreating
  the finished work. Report the concrete user-facing effect, not a request for
  the user to repair TARS state.
- For high-latency remote observation, group related bounded probes into one
  execution when they share the same approved environment, and retain the
  observed fixtures for local analysis. Once an incompatibility is reproduced,
  test the candidate end-to-end against the actual consumer before further
  exploration. Do not treat direct test-function calls as a passing test suite.
