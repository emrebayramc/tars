"""Git worktree allocation for coding-capable sub-agents."""

from __future__ import annotations

import json
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tars.agentic.workspace.checkout_executor import run_checkout_command, uses_remote_checkout


@dataclass(frozen=True)
class IsolatedWorktree:
    path: str
    branch: str


class WorktreeAllocationError(RuntimeError):
    """Raised when a coding sub-agent cannot receive an isolated checkout."""


def _git(cwd: Path, *args: str, state: dict[str, Any] | None = None) -> str:
    try:
        result = run_checkout_command(["git", "-C", str(cwd), *args], str(cwd), state, timeout=30)
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
        raise WorktreeAllocationError(str(exc)) from exc
    if result["returncode"]:
        detail = (result["stderr"] or result["stdout"]).strip()
        raise WorktreeAllocationError(detail or "git command failed")
    return result["stdout"].strip()


def remove_isolated_worktree(
    cwd: str, workspace: IsolatedWorktree, state: dict[str, Any] | None = None,
) -> None:
    """Remove an unused task worktree and its branch."""
    source = Path(cwd) if uses_remote_checkout(state) else Path(cwd).resolve()
    _git(source, "worktree", "remove", "--force", workspace.path, state=state)
    _git(source, "branch", "-D", workspace.branch, state=state)


def allocate_isolated_worktree(
    cwd: str, state: dict[str, Any] | None = None, *, base_ref: str | None = None,
) -> IsolatedWorktree:
    """Create a task branch and worktree at the selected commit.

    The parent owns its lifetime. Completed work can be explicitly released after
    handoff; unfinished work and uncommitted or ignored contents remain protected.
    """
    source = Path(cwd) if uses_remote_checkout(state) else Path(cwd).resolve()
    if not uses_remote_checkout(state) and not source.is_dir():
        raise WorktreeAllocationError(f"working directory does not exist: {source}")
    if _git(source, "rev-parse", "--is-inside-work-tree", state=state) != "true":
        raise WorktreeAllocationError(f"working directory is not a Git worktree: {source}")

    if base_ref is not None:
        if not isinstance(base_ref, str) or not base_ref.strip():
            raise WorktreeAllocationError("base_ref must be a nonempty Git ref")
        base = _git(
            source, "rev-parse", "--verify", "--end-of-options",
            f"{base_ref}^{{commit}}", state=state,
        )
    else:
        base = "HEAD"
    common_dir = Path(_git(
        source, "rev-parse", "--path-format=absolute", "--git-common-dir", state=state,
    ))

    token = uuid.uuid4().hex[:12]
    branch = f"tars/task-{token}"
    destination = common_dir / "tars-worktrees" / token
    _git(source, "worktree", "add", "-b", branch, str(destination), base, state=state)
    return IsolatedWorktree(path=str(destination), branch=branch)


def isolated_workspace_for(
    subagent_type: str,
    cwd: str,
    state: dict[str, Any] | None = None,
    base_ref: str | None = None,
) -> tuple[str, IsolatedWorktree | None] | str:
    if subagent_type not in {"shell", "general"} and not (
        subagent_type == "explore" and base_ref is not None
    ):
        if base_ref is not None:
            return "task: base_ref is supported for explore, shell, and general subagents"
        return cwd, None
    try:
        workspace = allocate_isolated_worktree(cwd, state, base_ref=base_ref)
    except WorktreeAllocationError as exc:
        return f"task: unable to allocate an isolated Git worktree: {exc}"
    return workspace.path, workspace


def workspace_summary(workspace: IsolatedWorktree | None) -> str:
    if not workspace:
        return ""
    return f"Isolated worktree: {workspace.path} (branch `{workspace.branch}`).\n"


def release_isolated_worktree(cwd, workspace, state=None):
    from tars.agentic.subagents.worktree_release import RELEASE_PROGRAM
    from tars.server.remote_tool_inbox import require_remote_tool_dispatch

    if state is not None:
        require_remote_tool_dispatch(state)
    try:
        receipt = run_checkout_command(
            ["python3", "-c", RELEASE_PROGRAM, cwd, workspace.path, workspace.branch],
            cwd, state, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
        raise WorktreeAllocationError(str(error)) from error
    if receipt["returncode"]:
        raise WorktreeAllocationError(receipt["stderr"] or receipt["stdout"])
    try:
        result = json.loads(receipt["stdout"])
    except (TypeError, ValueError) as error:
        raise WorktreeAllocationError("Workspace release returned an invalid receipt") from error
    if (not isinstance(result, dict) or result.get("retained_branch") != workspace.branch
            or not isinstance(result.get("head"), str) or not result["head"]):
        raise WorktreeAllocationError("Workspace release receipt does not match its allocation")
    if "changes" in result:
        changes = result["changes"]
        if (set(result) != {"retained_branch", "head", "changes"}
                or not isinstance(changes, dict)
                or set(changes) != {"tracked", "untracked", "ignored"}
                or any(type(count) is not int or count < 0 for count in changes.values())
                or not any(changes.values())):
            raise WorktreeAllocationError("Workspace release returned invalid change counts")
        return result
    restore = result.get("restore_argv")
    if (not isinstance(restore, list) or len(restore) != 7
            or restore[:2] != ["git", "-C"] or not isinstance(restore[2], str)
            or restore[3:] != ["worktree", "add", workspace.path, workspace.branch]):
        raise WorktreeAllocationError("Workspace release receipt does not match its allocation")
    return result
