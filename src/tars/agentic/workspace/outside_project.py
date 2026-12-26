"""Changes outside the open project, which need the user's approval unless their folder is always allowed."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any

_OUTPUT_TOOLS = frozenset({"GenerateVideo", "GenerateNarration", "GenerateSpeech"})


def _changed_paths(name: str, args: dict[str, Any], cwd: str) -> list[Path]:
    from tars.agentic.tools.tool_batch_read_revision import mutation_paths

    if name == "Shell":
        # The model declares what a command changes; it is never inferred from the command text.
        paths = [Path(path).expanduser() for path in args.get("changes_outside_project") or []]
    elif name in _OUTPUT_TOOLS:
        paths = [Path(args["output_path"]).expanduser()] if args.get("output_path") else []
    else:
        paths = [Path(path) for path in mutation_paths(name, args)]
    return [(Path(cwd) / path).resolve() for path in paths]


def _within(path: Path, folders: list[Path]) -> bool:
    return any(path.is_relative_to(folder) for folder in folders)


def _in_project(path: Path, folders: list[Path]) -> bool:
    """Git's own folder is not project content, though a subagent's worktree can be inside it."""
    holders = [folder for folder in folders if path.is_relative_to(folder)]
    if not holders:
        return False
    nearest = max(holders, key=lambda folder: len(folder.parts))
    return path.relative_to(nearest).parts[:1] != (".git",)


def _worktrees(cwd: str) -> list[Path]:
    """The project's repository and its registered worktrees; none when it is not in Git."""
    listed = subprocess.run(
        ["git", "-C", cwd, "worktree", "list", "--porcelain", "-z"], capture_output=True, text=True,
    )
    return [
        Path(field.removeprefix("worktree ")).resolve()
        for field in listed.stdout.split("\0") if field.startswith("worktree ")
    ]


def outside_changes(state: dict[str, Any] | None, batch: list, cwd: str) -> list[str]:
    """Paths that these calls change outside the project and its worktrees, in order."""
    from tars.agentic.objective.objective_result_fence import receipt_owner
    from tars.execution_policy import policy_for_state
    from tars.project.allowed_folders import allowed_folders

    if state is None or policy_for_state(state).configured:
        return []
    if state.get("_remote_execution_required") or state.get("_tool_result_queue") is not None:
        # The paths are on the user's computer, where the app refuses file edits outside the project.
        return [path for _, name, args in batch if name == "Shell"
                for path in args.get("changes_outside_project") or []]
    project = Path(cwd).resolve()
    temporary = [
        folder for folder in (Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve())
        if not project.is_relative_to(folder)
    ]
    outside = list(dict.fromkeys(
        path for _, name, args in batch for path in _changed_paths(name, args, cwd)
        if not _in_project(path, [project]) and not _within(path, temporary)
    ))
    if not outside:
        return []
    user_id = str(receipt_owner(state).get("user_id") or "")
    allowed = [Path(folder) for folder in allowed_folders(user_id)]
    checkouts = [project, *_worktrees(cwd)]
    return [
        str(path) for path in outside
        if not _within(path, allowed) and not _in_project(path, checkouts)
    ]


def folders_to_allow(state: dict[str, Any], paths: list[str], cwd: str) -> list[str]:
    """What "Always allow" would cover: each path's repository or folder. Empty when that is not offered."""
    if state.get("_remote_execution_required") or state.get("_tool_result_queue") is not None:
        return []
    folders = set()
    for path in map(Path, paths):
        folder = path if path.is_dir() else path.parent
        folder = next((parent for parent in (folder, *folder.parents) if (parent / ".git").exists()), folder)
        if _within(Path.home().resolve(), [folder]) or _within(Path(cwd).resolve(), [folder]):
            # The folder holds the home folder or the project, so only the file itself can be allowed.
            if path.is_dir():
                return []
            folder = path
        folders.add(str(folder))
    return sorted(folders)
