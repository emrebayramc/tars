---
name: merge_conflict_resolution
trigger: merge conflict, resolve conflicts, fix merge conflicts, git merge conflict, conflict markers, unmerged files
description: Resolve git merge conflicts quickly without false-positive scans or unnecessary validation loops.
---

# Merge Conflict Resolution (Fast + Non-Looping)

Use this when the user asks to resolve merge conflicts.

## Workflow

1. **Check authoritative conflict state first.**
   - Run `git diff --name-only --diff-filter=U`.
   - Treat this as source of truth for whether merge conflicts still exist.

2. **Resolve only the unmerged files.**
   - Read only files listed as unmerged.
   - Apply minimal conflict resolution edits; avoid unrelated refactors.

3. **Confirm conflicts are actually cleared.**
   - Re-run `git diff --name-only --diff-filter=U` and require empty output.
   - If needed, scan only touched/unmerged files for strict markers: `<<<<<<<`, `=======`, `>>>>>>>`.
   - Do **not** do broad repo marker scans that hit vendored/minified separator banners.

4. **Stop the conflict workflow once clear.**
   - If unmerged output is empty and strict markers are absent in touched files, mark merge conflict task complete.
   - Do not loop between status checks and repeated file re-reads.

5. **Validation policy for merge-conflict turns.**
   - Do **not** run tests/lints by default just because conflicts were resolved.
   - Prefer CI (for example GitHub Actions) for routine coverage.
   - Run local validation only when the user explicitly asks, when reproducing a concrete runtime failure, or when CI evidence is unavailable for a required merge-ready claim.

## Guardrails

- Prioritize deterministic merge completion over broad “safety” scans.
- If blocked by environment issues (missing deps/interpreter), report that as an environment validation block; do not keep retrying the same failing validation command.
- Keep final reporting explicit: unmerged-file check result, touched files, and whether local validation was intentionally skipped.
