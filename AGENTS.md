# TARS agent instructions

These instructions are for AI coding agents working on TARS. Human
contributors: the design rules apply to you too, but follow
`CONTRIBUTING.md` for tests and checks.

Your job is to improve TARS; make it the best coding harness out there.

Build a reliable coding agent. Correctness and completion beat novelty.
Keep the harness simple and lean.

## Architecture

- One visible stream per turn; no hidden runtimes or reviewer gates.
- Admit executable continuations with a selected step; never clear focus without
  committing its replacement. Do not replace terminal answers with generated
  completion reports.
- Users choose modes and continuations.
- Subagents are explicit, named, and visible.
- Tools are focused and prompts are short.
- Latest user intent overrides stale context.

## Simplicity and leanness

- Choose the simplest design that meets the need. Reuse what works before
  adding a layer, tool, or dependency.
- Build for current needs. Add flexibility when a real use case calls for it.
- Remove dead and duplicate code. Retire old paths when their replacements land.
- Keep always-loaded guidance tiny.
- Prefer a name-plus-one-line-description catalog with an on-demand load tool.
- Put procedures in focused skills, not global docs.
- Remove obsolete guidance when adding guidance.
- Preserve model choice; do not hardcode skill activation.
- Explain things in plain language. Lead with the point and keep only the
  details the user needs.
- Let the model decide response detail; guide concision in prompts, never hide or
  trim model answers to enforce style.
- Let the model choose domain tools and commands from workspace skills; do not
  hardcode domain-specific CLI preferences, cost caps, or fallbacks in TARS.
- Do not infer user intent, skill choice, task status, success, or response
  meaning from regexes or substrings of natural language. Use typed state,
  explicit tool evidence, and model judgment; parse only defined protocols.
- Fix missing semantics in the agent architecture, not with keyword gates.
- Measure context/schema cost on real sessions.

## Working rules

- Read before editing; match existing style and scope.
- For an approved tool, trace the exact grant through server admission, remote
  descriptor, and executor leaf; do not negate approval with a second veto.
- The model chooses whether a Shell command needs approval via its typed tool
  argument; never infer approval from command text. User policy remains binding.
- Before changing TARS, compare against relevant TARS session exports and
  recent primary-source research on coding-agent harnesses when available.
  Ground decisions in those observations without over-architecting.
- Trace a failure to its first invalid state and producer. Separate proven cause
  from unknown raw details; fix the root contract with the smallest coherent
  change. Do not mask it with post-corrections, workarounds, hacky solutions,
  or hardcoded decisions.
  Reproduce the original failure path instead of testing only a retry or fallback.
- Before claiming a fix, distinguish local code from deployed behavior and check
  the user outcome for independent unresolved blockers.
- Never swallow Python exceptions unless explicitly requested.
- Do not write tests. Keep the existing suite lean; delete obsolete or redundant
  tests. If a failing test does not expose a problem in the actual code, delete
  it instead of changing it to pass.
- Do not run tests, lint, builds, compilation, or local/remote CI checks unless
  the user explicitly requests validation. Review, fix, push, and merge requests
  do not authorize checks. Use existing evidence; do not inspect, poll, or wait
  for CI. Do not bypass required GitHub merge controls.
- For proven TARS turn or session analysis, read
  `src/tars/skills/tars_session_debug.md`. Follow its export-first provenance
  rules; a generic workspace session identifier is not TARS provenance.

## Validation

The check commands are in `CONTRIBUTING.md` (Checks). Run them solely on
explicit user request.

## Repository

- `src/tars/`: agent runtime and tools.
- `tars-code/`: IDE integration; follow its `AGENTS.md`.

When TARS behavior fails, fix the reusable cause in code or a focused skill.
Done means the user intent is met and the result is coherent and verifiable.
