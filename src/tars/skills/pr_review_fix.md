---
name: pr_review_fix
trigger: fix pr review, pr review fix, address review comment, resolve review comments, pushed now, review again, re-review fix, pr feedback fix
description: Fix PR review comments, then commit and push the same PR head. Not for read-only review.
---

# PR Review Fix

Use this when the user asks to fix PR review comments or follow up after review feedback.
Call `SelectPrWork` with `kind: "fix"`, the reviewed PR, and an exact quote from
the current user's request before reading that PR or delivering fixes.
Resolve the target from the conversation for contextual requests or approvals;
the latest message need not repeat its number. For authorized consolidation,
select the destination PR and include source PRs in `read_only_prs`.
For multiple independent PR fixes in one user message, declare the other targets
in `remaining_prs` on that message's first selection. Deliver the selected fix
before selecting one of those remaining targets.

## Workflow

1. **Scope edits to the findings and the contract they affect.**
   - Start from the reported blocking comment(s), original acceptance criteria, source material, and touched files. Prior review findings are evidence to reconcile, not the complete set of cases.
   - Inspect adjacent source variants and real consumers read-only when needed to establish the affected behavior. Avoid broad refactors or unrelated edits.
   - Apply the smallest finding-specific fix; extract the relevant code if the file exceeds the modularity threshold. Do not open a second PR unless the user asks.

2. **Lock to the target PR head branch first.**
   - Reuse the snapshot's full PR URL, head repository, branch, SHA and complete file inventory. Reuse the recorded checkout path for that PR, with a fresh branch/HEAD check; do not start again in the session's main checkout or inventory all worktrees when the target path is known.
   - Verify the selected checkout and push destination belong to that PR before edits or validation. If they differ, locate the existing matching worktree; never switch/reset another checkout or push its changes merely because the destination ref is known.
   - Keep the absolute worktree path, branch, revision and supporting call IDs in delivery `working_context`, including when delivery uses Shell. This is historical access context, not proof of current HEAD or permission for another task.

3. **Implement the smallest safe patch.**
   - Trace each finding to its first invalid state and producer; follow the changed output through its actual consumer. Make only the minimum edits needed to resolve the affected contract.
   - Account for supported entry paths, entity identity, lifecycle/time anchor, reset/retry behavior and downstream row/key alignment where the changed contract involves them.
   - Keep the diff tight for fast re-review.

4. **Establish evidence without expanding validation authority.**
   - Source-review the original failure path, a normal case, and its nearest lifecycle variant through the producer and consumer. A broad green check does not establish a specific semantic case.
   - Tests, lint, builds, compilation and CI inspection require the user's authorization where workspace/task policy says so. Missing evidence, PR finalization and this skill are not permission. Reuse available receipts only for their actual checkout, revision, changed content and scope; disclose gaps.
   - When authorized, use the repository's recorded toolchain and focused target in the verified worktree. Do not guess a generic runtime, install a fallback, or repeat a check already applicable to the same content. Use quiet/non-interactive waiting with a final outcome receipt and retain verbose output outside model input.
   - Classify failures before changing code: fix defects in the affected contract; report unrelated infrastructure or packaging failures without expanding the patch. Do not add tests against workspace policy.

5. **Commit and push attempt are mandatory before completion.**
   - If there are code changes, commit with a focused message.
   - `PrReviewFixDelivery` takes the explicit `repository_path`, full PR URL, `expected_head_oid`, head branch and literal changed paths. It verifies identity and scope before any validation/mutation and records the checkout for later turns. Omit `validation_command` when checks are unauthorized or applicable evidence is already available; omission is not a passing validation result. Set `run_git_hooks` explicitly under the user's and repository's policies; do not run validation indirectly through hooks or bypass required controls.
   - Where exact-command execution policy requires Shell, use individually authorized commands in that same verified checkout; a compound tool's approval cannot authorize its future commands. Respect validation restrictions in commit hooks too.
   - Push the verified commit to the PR's verified head repository/ref, not another checkout's HEAD.
   - Do not finalize with "fixed locally" only.

6. **Verify PR head moved to your local commit.**
   - Re-read `gh pr view --json headRefOid,headRefName,headRepository,headRepositoryOwner,url` after push attempt so the pushed repository can be matched to the PR head.
   - Success means PR `headRefOid` matches the full local commit SHA and the intended checkout remains coherent.
   - Reconcile the changed behavior and remaining acceptance criteria against the final diff and authorized evidence. If a review-and-fix cycle was requested, review the changed contract and unresolved findings again; do not restart settled, unchanged investigations. Distinguish source review from runtime validation.

7. **If push fails, report concrete unblock steps.**
   - Include exact failing command/error.
   - State what remains: commit done/not done, push attempted yes/no, PR head updated yes/no.

## Guardrails

- Correct completion matters more than an artificial turn or call target.
- Do not claim done without a concrete push attempt.
- If there are no file changes, state that explicitly and still report push result (`Everything up-to-date` or equivalent).
- A push is a milestone, not the end of an authorized review/fix cycle.
- Use existing validation; do not add tests when project rules prohibit them.
