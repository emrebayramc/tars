---
name: github_pr_creation
trigger: create pr, create a pr, raise pr, raise a pr, open pr, open a pr, create pull request, raise pull request, open pull request, submit pr, make a pr
description: Create/raise a GitHub PR. Not for read-only review or review-comment fixes.
---

# PR creation workflow

Use this skill when the user asks to create, raise, or open a GitHub PR.

## Required workflow

1. Check git state before the first repository edit, not just before commit/push/PR commands.
   - Confirm current branch.
   - Confirm default branch (`main`/`master`).
   - Inspect staged/unstaged/untracked files.
   - Confirm current HEAD.
   - Compare commits and changed paths on the current branch against the intended PR base. A non-default branch may still belong to a different task; judge its history and diff against the request before editing.
   - Read the issue, contract, and referenced source material before choosing an implementation. Identify source variants and behavioral boundaries that could invalidate a happy-path example; record which are still unknown.
   - If the change produces data consumed elsewhere, trace the real consumer through its final result and any relevant identity or lifecycle handling. Read-only verification may cross the allowed edit boundary.
2. Establish the intended PR head before the first edit.
   - Do not use `--base <default> --head <default>`.
   - Use a feature branch for the PR head. If the checkout is on the default branch or an unrelated feature branch, create an isolated branch/worktree from the intended base and work there; do not carry unrelated commits into the new PR.
   - Preserve pre-existing staged, unstaged, and untracked changes. Move only changes attributable to this request to the new head; if they cannot be separated safely, leave the source intact and ask before editing or committing.
   - Checkout isolation does not require a second agent. Keep a small known change
     in the current context; delegate only an independent remaining question or
     deliverable, not the entire creation/recovery/validation lifecycle by default.
3. Prepare delivery on the PR head branch.
   - Compare the diff's behavior to the user's chosen approach, including integrations and cases the diff does not cover. A selected experiment is not a decision to ship it. Separate optional checks from release prerequisites.
   - Reconcile required issue criteria and inherited review points against tool evidence. If a criterion remains unverified, state it in the PR and do not use an issue-closing keyword; keep the remaining work explicit in the selected continuation.
   - A fetched issue is task evidence, not an authenticated user quote for `set_user_constraints` with `source_id: "current"`.
   - Before committing, self-review the changed behavior against the actual source and acceptance criteria. For each affected contract, check a normal case and a neighboring counterexample chosen from relevant identity, hierarchy/boundary, persisted/resumed state, concurrency, or failure/side-effect behavior. Exercise real producer output through its consumer; mocks shaped like the implementation and a passing happy-path sample are not independent evidence. Keep unknowns explicit rather than inventing a passing case.
   - Inspect the repository's formatting, lint, test, and PR-title rules. Run only checks authorized by the current user instructions and workspace policy; creating a PR does not override a no-validation policy. Review the complete diff for regressions and state any unverified consumer or source cases.
   - Stage only intended files and commit with a clear message.
   - If there are no changes, stop and explain why PR creation cannot proceed.
4. Push and verify the head branch update.
   - Push with upstream.
   - Treat `Everything up-to-date` as no new push.
5. Create the PR with explicit base and head.
   - Base = default branch unless user asked otherwise.
   - Head = feature branch.
   - Before requesting usage, call `RequestToolPack` with `pack: "project"`. It exposes project tools on the following model step.
   - `GetUsageStats` supplies an optional, non-consuming usage footer for the PR body. Include it when reporting usage; it is checkpointed only after the published PR body is verified.
   - If usage reports `pending_pr_url`, verify that PR body before preparing another PR footer.
   - Pass the body as actual Markdown newlines via `--body` or a local `--body-file`; do not use literal `\n` strings or `--fill`.
6. Verify post-create state before reporting success.
   - Fetch PR URL/number.
   - Confirm PR head SHA matches local HEAD.
   - For Shell-created PRs, use `GetPullRequestSnapshot` with the returned PR URL to confirm the published body has the intended Markdown, acceptance gaps, and any reported usage footer. This readback commits a matching usage checkpoint.
   - Confirm the PR's base-to-head commits and changed-file inventory contain only the intended work.
   - Do not poll, watch or wait for CI to hand off the PR. Inspect CI only when
     separately authorized by the current user instructions and workspace policy;
     never imply checks passed when they were not inspected. State validation gaps
     and observed blockers in the PR.
   - If a required GitHub review prevents a normal merge, name that prerequisite.
     Conversation approval cannot satisfy a required reviewer. Do not request
     redundant conversational approval for already authorized work; tool-specific
     approval policy still applies. Check applicable workspace policy before
     treating a normal review block as a prohibition on an explicit admin route.
   - Report branch, commit, push result, and PR URL.
7. Run a reviewer handoff only when the user explicitly asks for PR review.
   - The separate reviewer task is optional; it does not replace the main agent's pre-commit self-review in step 3.
   - Start `Task(subagent_type="general", run_in_background=true)` whose prompt includes the PR URL/number, base, head, verified head SHA, and: load `pr_review`, stay read-only, return source-focused findings and residual risks. Include merge-readiness/CI only when the user asked for that intent.
   - Use `AwaitShell` for activity and completion. Do not treat a running receipt as
     a completed review. Summarize the final findings; if blocking, fix in the main
     session with `pr_review_fix`, verify the new head, and re-review until clear or blocked.
   - If the user only asked to create a PR, stop after the transparency report.

## Guardrails

- Do not run bare `git push` from default branch when the intent is to create a PR.
- Do not edit on an unrelated feature branch merely because it is not the default branch.
- Do not claim a PR exists unless the create command returned a PR URL/number.
- Do not claim the PR body or its usage is correct until the created PR has been read back.
- If auth, permissions, or conflicts block the flow, report the exact failing command and the next action the user must take.
