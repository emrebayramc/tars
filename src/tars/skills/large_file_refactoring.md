---
name: large_file_refactoring
description: Splitting an oversized file into modules or multi-pass refactoring of an existing large file. Not for creating new files or routine feature edits.
---
# Refactor / multi-edit skill

Read before several edits to one file, or before splitting a large file into modules.

## Modularity guard

Never ask or recommend a refactor during review, investigation, planning, or other read-only work. Temporarily generated files bypass the guard. When an oversized non-generated file must change, extract the relevant code into a new focused file, wire it in, and continue without asking. Direct edits to an oversized source file are blocked unless the edit shrinks the file or brings it under the modular limit.

## Batch edits — never drip-feed

When changes span one or more files, send ALL intended edits in ONE `MultiFileBulkStrReplace` call using `files=[{path, edits}]`. Do not issue serial edit calls across model rounds: TARS flags repeated single edits to one file, and serial edits break later anchors and force re-reads. The complete request is preflighted before any writes; if validation fails, fix the failing anchor and resend the complete batch. One read → one batched edit → verify.

`old_str` must match exactly once. On repetitive files, include enough surrounding context.
Apply and verify source edits before deleting dependent files. Do not mix `Delete` with
`MultiFileBulkStrReplace` or `Write` in one tool batch; a failed
edit must leave dependencies intact.

## Opportunistic edits during implementation

When implementing (not refactoring): extract a small helper from a function already being edited if it isolates new logic; put genuinely new functionality in a new focused file when practical; otherwise do not restructure.

## Function-first extraction

Prefer moving whole functions unchanged into focused modules before behavioral cleanup.

1. `FileOutline` and group symbols by responsibility.
2. Move pure helpers/constants first with wrappers at the old path.
3. Migrate callers in small batches; keep signatures stable during migration.
4. Delete wrappers/dead imports in one atomic cleanup.
5. Validate after each batch with the checks the workspace already uses (for example `ReadLints` and its existing tests).

If a function depends on many globals, first extract a tiny context/parameters object, then move it unchanged.

## Safe loop

A user approval to refactor authorizes the full planned pass list. Do not stop after a tiny shrink and ask whether to continue.

Per pass: baseline → one cohesive transformation → atomic edits → focused validation → continue while known work remains. Stop only when done, blocked, scope changes, or a runtime deadline hits.

Done when callers are migrated or intentionally wrapped, dead wrappers/imports are gone, focused validation passes, and leftover work is explicitly out of scope or blocked.

## Anti-loop

- Keep an active working set for the current pass only.
- If you re-read the same range twice without new edits, adjust the plan.
- Do not mix unrelated lint cleanup into the pass.
- Report progress after every 1–3 cohesive extractions; ask only when scope/behavior/destructive risk changes or validation blocks.
