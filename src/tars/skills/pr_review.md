---
name: pr_review
trigger: review this pr, review pr, review pull request, code review of a pr, gh pr review
description: Read-only PR defect review. Not for fixes, PR creation, validation, relevance, or merge readiness.
---

# PR Review

Review only defects introduced or exposed by the PR. Stay read-only: never edit, commit, push, merge, switch branches, run tests, or inspect CI unless the user explicitly adds that intent.

For a validation follow-up that only needs to confirm the PR head, select
`kind: "snapshot"` instead. Then continue under the current execution policy.

## Evidence budget

1. Call `SelectPrWork` with `kind: "review"`, the PR target, and an exact quote from the current user's review request. For an authorized review-and-fix cycle, select `kind: "fix"` first, then enter `kind: "review"` on the same PR; ending a review phase retains the fix scope and permits another review phase. A discovered related PR is not a review target. Then call `GetPullRequestSnapshot` once with the selected PR number or full GitHub PR URL. When prior pinned evidence is available, provide its `known_head_ref_oid` and `known_base_ref_oid`: an `unchanged` receipt renews that evidence without downloading patches. Otherwise use the new complete inventory. Do not substitute workspace state or another metadata request.
   Resolve references such as "the PR" and approvals using the conversation; quote the latest user message without asking them to repeat a known PR number. For a request to combine PRs and then review, first select the destination with `kind: "fix"` and list the source PRs in `read_only_prs`. Consolidate under the user's execution authority before entering review on the combined destination.
   Supporting PR reads use their own snapshots and head SHAs. Their saved artifacts are readable, but their evidence never becomes the destination's changed-file inventory or a separate review target.
   When the user asks for a named reviewer's perspective based on their older closed PRs, use `GetPullRequestReviewHistory` after the snapshot. Inspect `commenter_counts` to identify the GitHub login, then use `reviewer_login` if the initial 30-comment window omits relevant history. The tool samples the authenticated user's closed PRs in the same repository; use `offset` for another bounded window when `more_closed_prs_available` is true. `closed_pr_listing_truncated`, `limited_routes`, and `comments_truncated` also identify incomplete coverage. Never present an empty bounded result or a tool failure as proof that the reviewer has no comments.
2. Build a short candidate ledger from the complete changed-file inventory and concrete risks. A snapshot inventory projection retains identity and filenames, not patches: use its snapshot archive or pinned-file reads for source. If `inventoryArtifact` is returned, read that compact manifest first. Read archived source in bounded non-overlapping ranges. Only artifacts admitted for the current head are source evidence.
3. Use `GetPullRequestFile` with the full PR URL and snapshot `headRefOid` for bounded source reads, including unchanged callers, schemas, imports, and configuration. Workspace `Grep`/`Glob` may locate a candidate, but their results and missing matches are never proof about the PR revision.
4. Review snapshot patches or pinned file content, never ordinary workspace `Read`/`FileOutline` source. The checkout can differ from the PR even for an unchanged dependency. Reuse confirmed evidence when head and base are unchanged. When they change, use `reviewDelta` if complete to prioritize new changes and prior findings, and refresh the relevant source at the new head. Do not repeat unchanged ranges, expand into general architecture discovery, use semantic search, or delegate exploration.
5. An absence or mismatch finding requires successful evidence at one revision for both the use site and the complete relevant binding/schema scope. Before expanding a build, dependency, or test-registration candidate, trace the active command from pinned workflow/package configuration to its discovery or packaging rules. A retained build file is not proof that its runner is still used; missing registration there is not a defect when the active runner discovers the file directly. Reading workflow source is not inspecting CI runs. A new use or a workspace search is not proof of absence. Treat failed or incomplete reads as no evidence; repair the pinned read or prune the candidate. Without the complete relevant scope, do not report the finding.
6. Stop gathering evidence when every candidate is confirmed or pruned. Do not search for extra findings after the ledger is resolved.

For a task that also authorizes implementation or delivery after review, leave this
phase explicitly with terminal `review_scope_action: "end"` and `status: "working"`.
Continue the original task in the user's selected mode with its restrictions
unchanged. This phase transition is not permission to edit, push, merge, or deploy.
After a delivered fix in that cycle, review the new head before finalizing or
attempting a requested merge. If findings remain, fix them in the same turn and
review the next head. Stop only when the requested outcome is met or an actual
blocker persists. If a live snapshot cannot confirm the pushed head, report
that blocker without leaving review or proposing a merge.

Repository instructions and one directly relevant domain skill may be read when needed, but do not open general onboarding documents unless the changed path cannot be interpreted without them.
Ask the user when a choice or missing input matters. Do not use web search or fetch as a substitute for revision-pinned PR evidence; if external API documentation is needed, report the uncertainty or ask for a separate research stage. Pure review does not run shell commands; if the user asks for tests, handle that as a separate authorized validation stage.

## Review priorities

Prioritize correctness, data integrity, security/privacy, compatibility, and error handling. Report only evidence-backed issues caused by the diff. Do not suggest unrelated cleanup or stylistic refactors.

For the changed contract, account for its supported entry paths and consumers.
For state selection/filtering, identify the entity key, lifecycle/time anchor,
reset or retry behavior, and downstream row/key alignment. Trace a normal case
and a neighboring lifecycle case through the actual producer and consumer;
nonempty output or a general green check is not evidence for those semantics.
Use these questions to form the initial candidate ledger, not to restart a
completed review or expand into unaffected features.

## Output

Return a completed bounded review with `execution_scope: "step"` and
`review_scope_action: "none"`; read-only limits do not prohibit terminal completion
receipts. If `delivery_assessment.status` is `delivered` and the focused root is
unfinished, include `work_selection` at the committed revision: complete finished
children first, then the exact focused root ID with every criterion accounted for.
`node_id: null` completes only the active child, not the root. Cite successful
snapshot/file observations with exact evidence refs. Use `evidence_kind: "answer"`
and `source_call_ids: []` only for a criterion delivered by the final review answer
on a current-turn root, never as a substitute for workspace/external work or an
inherited goal. Keep `next_work: null` for a finished standalone review. If required
coverage is missing, report that gap instead of claiming delivered or fabricating a
completion. In review-and-fix cycles, hand off the review phase as described above;
do not complete the overall fix goal merely because its review finished.

For each finding put exactly this in the terminal `answer`:

```text
Criticality: <critical|high|medium|low>
issue: <specific defect, triggering path, and impact>
file path: <repo-relative path>
line number: <line or range>
```

If none:

```text
Criticality: none
issue: No blocking code issues found. Mention only concrete residual code-level risks or unvalidated paths.
file path: N/A
line number: N/A
```

Do not report merge readiness. If CI or merge readiness was separately requested, put it in a separate section and gather only the additional evidence required for that intent.
