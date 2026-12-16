---
name: isolated_coding_worktrees
trigger: concurrent coding agents, coding worktree, agent branch, parallel coding, isolated branch
description: Coordinating parallel coding subagents or task-branch worktrees. Not for single-agent work.
---

# Isolated coding worktrees

Use this skill for concurrent coding-agent work, or when a user asks how task branches are managed.

1. Separate checkout isolation from delegation. Keep a narrow, already-understood
   change with the current agent. Use the workspace's normal Git branch/worktree
   workflow when isolation alone is needed; record its ownership and release the
   clean temporary checkout after delivery. Use a coding-capable `Task` only for
   genuinely separable work that benefits from another agent.
2. TARS automatically allocates a Git worktree and unique `tars/task-*` branch from the caller's current `HEAD` before the subagent starts. The parent owns its handoff and release. Never ask the user to repeat this instruction or add it to the delegation prompt.
3. Read the task result's worktree path and branch when coordinating, reviewing, committing, or merging its work. Separate task branches can run concurrently; the primary checkout remains untouched.
4. If allocation fails or the directory is not a Git worktree, do not run the coding subagent in the shared directory. Report the allocation error and resolve the repository state first.
5. Explore-only and `best_of_n` tasks have their own non-editing/snapshot semantics and do not receive task branches.
6. Give a coding worker one bounded deliverable with its already-known source
   paths and evidence references. On a paused checkpoint, inspect its retained
   progress and transcript before resuming; do not restart discovery or read
   unchanged files just to reconstruct work the worker has already recorded.
   While it runs, use source-linked activity to distinguish new findings, attempted
   edits, and evidence retrieval. Use `action.kind=status` for a full snapshot;
   `wait` waits for new activity and may return before completion. If it is
   recycling evidence, change the next approach or cancel before taking over;
   do not ask it to repeat the same investigation in another segment.
7. After consuming a completed worker's result, integrate its changes and move
   referenced artifacts to their durable location. Use `AwaitShell` with its
   `task_id` and `action.kind=release_workspace`. This removes only a clean
   checkout, retains the branch and returns a restore command. If taking over an
   unfinished worker, explicitly use `action.kind=cancel` first; its transcript
   remains inspectable. Release waits for the worker to stop and protects dirty,
   untracked and ignored contents. A completed parent abandons its paused children
   but does not release their checkouts; an approval pause preserves continuations.
   Keep a checkout that still backs a delivered artifact or running preview.
   Explicit release waits for a stopped worker within the current call; it is not
   queued for another turn. Release is not proof of delivery.
8. Do not copy datasets or dependency environments into each task checkout.
   Reuse existing immutable inputs and record paths/hashes in the handoff.
   Use `workspace_artifact_lifecycle` for artifact retention and scratch cleanup.
