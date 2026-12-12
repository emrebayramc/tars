"""Compare sequential coding attempts in checkout-owned, registered worktrees.

Freeze the current workspace (including uncommitted files) once, then copy that
baseline into each attempt. Worktrees persist for inspection and integration.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

from tars.agentic.subagents.best_of_n_snapshot import snapshot_operation
from tars.agentic.subagents.checkpoint import IncompleteTask
from tars.agentic.subagents.shell import run_shell_subagent
from tars.agentic.subagents.workspace_lifecycle import record_workspace
from tars.agentic.subagents.worktrees import (
    allocate_isolated_worktree,
    remove_isolated_worktree,
)
from tars.server.remote_tool_inbox import require_remote_tool_dispatch

_log = logging.getLogger("tars.subagents.best_of_n")

_MAX_ATTEMPTS = 4
_MAX_SNAPSHOT_BYTES = 500 * 1024 * 1024
_DEFAULT_EXCLUDES = (
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
    "*.egg-info",
)


def _summarize_diff_stat(diff_text: str) -> str:
    if not diff_text:
        return "(no diff)"
    files_changed = 0
    additions = 0
    deletions = 0
    for line in diff_text.splitlines():
        if line.startswith("+++ ") or line.startswith("--- "):
            if line.startswith("+++ ") and "/dev/null" not in line:
                files_changed += 1
            continue
        if line.startswith("+"):
            additions += 1
        elif line.startswith("-"):
            deletions += 1
    return f"{files_changed} file(s) changed, +{additions} / -{deletions} lines"


def run_best_of_n(
    prompt: str,
    cwd: str,
    attempts: int = 3,
    state: dict[str, Any] | None = None,
    cancellation_event: threading.Event | None = None,
    delegation: dict[str, Any] | None = None,
) -> str:
    if attempts < 1:
        return "best_of_n: attempts must be >= 1"
    attempts = min(attempts, _MAX_ATTEMPTS)
    if state is not None:
        require_remote_tool_dispatch(state)

    # Use the same allocator as shell/general: no backend Path probes or tempdirs,
    # and every path handed to an IDE child is a registered repository worktree.
    snapshot_operation("measure", cwd, cwd, _DEFAULT_EXCLUDES, _MAX_SNAPSHOT_BYTES, state)
    baseline = allocate_isolated_worktree(cwd, state)
    record_workspace(state, f"workspace-{baseline.branch.rsplit('/', 1)[-1]}", baseline, cwd)
    _log.info("best_of_n baseline: path=%s branch=%s", baseline.path, baseline.branch)
    try:
        relative_cwd = json.loads(
            snapshot_operation(
                "copy",
                cwd,
                baseline.path,
                _DEFAULT_EXCLUDES,
                _MAX_SNAPSHOT_BYTES,
                state,
            )
        )
    except RuntimeError:
        # No attempt has started: discard this rejected allocation, not user work.
        # The dispatch guard prevents cleanup once cancellation has started.
        if state is not None:
            require_remote_tool_dispatch(state)
        remove_isolated_worktree(cwd, baseline, state)
        raise
    results = []
    for index in range(1, attempts + 1):
        if cancellation_event is not None and cancellation_event.is_set():
            return ""
        if state is not None:
            require_remote_tool_dispatch(state)
        workspace = allocate_isolated_worktree(baseline.path, state)
        record_workspace(state, f"workspace-{workspace.branch.rsplit('/', 1)[-1]}", workspace, cwd)
        _log.info(
            "best_of_n attempt %d: path=%s branch=%s",
            index,
            workspace.path,
            workspace.branch,
        )
        # The baseline is already filtered; filtering it again would lose staged
        # additions that are not in the baseline worktree's HEAD index.
        snapshot_operation(
            "copy",
            baseline.path,
            workspace.path,
            (".git",),
            _MAX_SNAPSHOT_BYTES,
            state,
        )
        # Let cancellation and executor failures propagate. Do not start another
        # attempt or clean up worktrees after the parent session has been cancelled.
        task_cwd = workspace.path if relative_cwd == "." else f"{workspace.path}/{relative_cwd}"
        summary = run_shell_subagent(
            prompt,
            task_cwd,
            state,
            cancellation_event=cancellation_event,
            delegation=delegation,
        )
        results.append((workspace, task_cwd, summary))

    def aggregate(*, resume: bool = False, decision: dict | None = None) -> str:
        sections = []
        for index, (workspace, task_cwd, summary) in enumerate(results, 1):
            if state is not None:
                require_remote_tool_dispatch(state)
            if (
                resume
                and isinstance(summary, IncompleteTask)
                and not summary.continuation_error
            ):
                child_decision = {**decision, "checkpoint_iterations": summary.iterations}
                summary = (
                    summary.resume(child_decision)
                    if getattr(summary, "accepts_decision", False)
                    else summary.resume()
                )
                results[index - 1] = (workspace, task_cwd, summary)
            diff_text = snapshot_operation(
                "diff",
                baseline.path,
                workspace.path,
                _DEFAULT_EXCLUDES,
                _MAX_SNAPSHOT_BYTES,
                state,
            )
            status = "incomplete" if isinstance(summary, IncompleteTask) else "completed"
            sections.append(
                f"## Attempt {index}\n"
                f"workspace: {workspace.path}\nbranch: {workspace.branch}\ncwd: {task_cwd}\n"
                f"workspace_owner: workspace-{workspace.branch.rsplit('/', 1)[-1]}\n"
                f"status: {status}\ndiff_stat: {_summarize_diff_stat(diff_text)}\n"
                f"\n### Sub-agent summary\n{summary.strip()}\n"
                f"\n### Diff (vs starting workspace)\n```diff\n{diff_text}\n```\n"
            )
        receipt = (
            f"# best_of_n results ({len(sections)} of {attempts} attempts ran)\n"
            f"prompt: {prompt[:300]}\n"
            f"baseline: {baseline.path}\nbaseline_branch: {baseline.branch}\n"
            f"baseline_owner: workspace-{baseline.branch.rsplit('/', 1)[-1]}\n"
            "(after integration, release clean workspaces with AwaitShell "
            "action.kind=release_workspace and their workspace_owner as task_id)\n\n"
            + "\n---\n".join(sections)
        )
        pending = [summary for _, _, summary in results if isinstance(summary, IncompleteTask)]
        if pending:
            return IncompleteTask(
                receipt,
                lambda decision: aggregate(resume=True, decision=decision),
                sum(summary.iterations for summary in pending),
                accepts_decision=True,
                continuation_error=(
                    pending[0].continuation_error
                    if all(summary.continuation_error for summary in pending)
                    else ""
                ),
            )
        for workspace in [baseline, *(workspace for workspace, _, _ in results)]:
            record_workspace(
                state, f"workspace-{workspace.branch.rsplit('/', 1)[-1]}",
                workspace, cwd, status="completed",
            )
        return receipt

    return aggregate()
