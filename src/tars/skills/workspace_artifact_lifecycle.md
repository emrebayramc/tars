---
name: workspace_artifact_lifecycle
description: Reuse generated inputs, outputs, and job receipts across turns; clean up only the scratch you own.
---

# Artifact Lifetime

Before creating another export, environment, build output, or report
directory, find the existing artifact and the operation, input revision, and
parameters that produced it. Reuse it when those inputs and the required
coverage are unchanged. A new turn or date is not a reason to copy data or
repeat finished work. State which new observation could change the result
before recomputing.

- For refreshes, work out what is new or changed before fetching or
  reprocessing everything. Reuse unchanged inputs and fetch only the delta.
- For work that spans turns, keep one small workspace-local manifest and read
  it first when continuing. Record each reusable input's path and identity
  (hash or immutable source), the parameters and code revision used, output
  paths, and any external job ID or tool receipt needed to resume. Update only
  entries that changed. Reference the manifest in
  `delivery_assessment.working_context` with the source call IDs so the next
  turn can reopen it directly.
- Keep reusable datasets, downloaded tools, and environments in one explicit
  shared location instead of copying them into each worktree or report. Do
  not modify an input another session is using.
- Give temporary files an owned lifetime using the workspace's usual cleanup
  mechanism. Keep the compact result, source paths, parameters, and hashes
  before deleting scratch. A failure must leave a useful diagnostic, not
  silently discard evidence.
- Keep final outputs and evidence that a session or handoff refers to, and
  record their location in `delivery_assessment.working_context`.
- When an external job is still running, do useful independent work and make
  one bounded status check instead of sleeping or polling. Report what you
  observed. Use `next_action_kind=wait` for work that needs the job to finish,
  and name that prerequisite. If the user asks you to monitor it, use bounded
  waits. Never resubmit a job just to get its result.
- A retained build or bundle includes its pinned source, dependencies, and
  configuration, not only the output file. Ignored scratch and caches do not
  replace missing pinned source.
- Before a costly or time-sensitive operation, check that the inputs its
  entrypoint needs exist, with read-only checks. Do not invent unrelated
  readiness requirements.
- Before finishing, account for generated files: kept output, reusable input
  or cache, or disposable scratch. Delete only scratch this operation owns and
  nothing else needs. Do not delete by age.
- After a subagent task is handed off, release its clean worktree with
  `AwaitShell(action.kind=release_workspace)`. Integrate tracked edits and move
  required ignored files first; release will not discard them. If the parent
  takes over unfinished work, cancel the task explicitly before release.
  Keep a checkout while a delivered file, evidence reference, or running
  preview still needs it.
- Leftovers with unknown ownership need an inventory and an explicit decision.
  Keep unique commits, active or paused sessions, and ambiguous files. Never
  delete operation journals to reclaim space: their receipts prevent replaying
  accepted operations. Browser profiles may contain login state.
