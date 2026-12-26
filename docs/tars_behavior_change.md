# TARS behavior changes

Use when changing prompt, routing, runtime, tool, mode, replay, or memory
behavior. This is architecture policy, not a task procedure skill.

## Invariants

- One visible stream per turn.
- User-driven modes and continuations.
- Explicit subagents; no automatic reviewer gate.
- Latest user request wins.
- Failures remain visible.

## Smart minimalism

When always-on context is expensive, use a small discovery surface plus one
on-demand loader.

Reference pattern:

- Catalog: each name plus one bounded description, so the right skill is
  discoverable without inlining bodies.
- Loader: `ReadSkill(name)` returns the body already held by TARS.
- Choice: the model selects skills; activation is not hardcoded.
- Domain procedures and command preferences belong in workspace skills, not
  generic Shell or desktop app gates or keyword-triggered prompt directives. Tool and
  evidence decisions use structured fields and explicit policy rather than
  regex or substring guesses over natural language and command/output text.
  Exact protocol identifiers and syntax parsing are not semantic routing.

Apply the pattern broadly:

1. Separate what every call needs from what can be fetched once.
2. Prefer names/ids over paths, schemas, or bodies; carry only the description
   needed to choose correctly.
3. Resolve locally when data is already in memory.
4. Remove duplicate guidance before shortening useful guidance.
5. Measure real prompt/schema chars before and after.

## Convergence

Improve convergence through explicit state and better next-action selection.
Never add call counters, rigid iteration limits, or artificial stop conditions.

## Short-context architecture

Use when changing response chaining, replay selection, compaction, or context
budgets.

1. Keep TARS history, tool evidence, and artifacts as the source of truth.
2. Provider response chaining (default `cross_turn`) only optimizes locally
   rebuildable input; any chain failure falls back to local replay. See
   [response chaining](model_routing_and_cost_policy.md#response-chaining).
3. Keep the verbatim tool working set bounded. Preserve requested/manual pins
   and the newest result exactly.
4. Budget automatic pins with ordinary recent evidence. Skip an oversized old
   item and keep selecting smaller useful ones; never let one large read crowd
   out the working set.
5. Keep compacted outputs recoverable through runtime call IDs, extracted
   facts, and the action ledger; backend artifact paths stay internal.
6. Validate default mode, replay selection under an oversized result, and exact
   preservation of explicit pins.

Do not solve cost by deleting persisted evidence, adding an iteration cap, or
making provider-side hidden state authoritative. Replay internals are
documented in `docs/session_state_internals.md`.

## Guidance placement

- Universal behavior: short core prompt.
- Procedures: focused skills.
- Project facts: `.tars/rules.md` or project skills.
- Active high-risk decisions: the section below.

## Decisions with rollback risk

- **Names first, bodies on demand.** Expose skill names and tool ids always;
  load bodies and full schemas on demand. Roll back if capabilities become
  undiscoverable or need hardcoded activation.
- **Response chaining stays recoverable.** Local replay must always be able to
  rebuild a turn; chaining only saves input. Disabling both chaining and
  sufficient replay caused expensive re-read loops. Watch for response-id
  continuity errors, missing prior evidence, or sharply more repeated reads.
- **Remote project skills.** When the backend cannot read the workspace, the
  desktop app sends fresh `.tars/skills/` content each turn so remote turns keep
  project guidance. Roll back if project skill names disappear from the
  catalog.

## Completion

Keep the change focused, update regression coverage, and verify the measured
quality/cost claim. Do not grow global docs to document a local mechanism.
