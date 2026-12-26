"""Capture the file revision visible when a batch Read is dispatched."""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any

from tars.agentic.workspace.read_dedup import path_revision
from tars.runtime_context import turn_scratch

_PATH_SCOPED_MUTATIONS = {"Write", "MultiFileBulkStrReplace", "Delete"}
_MAX_FINGERPRINT_BYTES = 2 * 1024 * 1024


def _stat_version(st: os.stat_result) -> tuple[int, int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _file_fingerprint(path: Path) -> tuple[int, str] | None:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return None
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_FINGERPRINT_BYTES:
            return None
        with open(fd, "rb", closefd=False) as fh:
            data = fh.read(before.st_size + 1)
            after = os.fstat(fd)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(data) != before.st_size or _stat_version(before) != _stat_version(after):
        return None
    return (before.st_size, hashlib.sha256(data).hexdigest())


def mutation_paths(name: str, args: dict[str, Any]) -> list[str]:
    """Files that a file-editing call names; empty for other tools and malformed arguments."""
    if name not in _PATH_SCOPED_MUTATIONS:
        return []
    files = args.get("files") if name == "MultiFileBulkStrReplace" else [args]
    if not isinstance(files, list):
        return []
    paths = [file.get("path") or file.get("file_path") for file in files if isinstance(file, dict)]
    valid = len(paths) == len(files) and all(isinstance(path, str) and path for path in paths)
    return paths if valid else []


def capture_mutation_paths(batch, cwd: str, state: dict[str, Any]) -> None:
    from tars.agentic.workspace.file_safety import _resolve_path

    for call_id, name, args in batch:
        paths = mutation_paths(name, args)
        if not paths:
            continue
        targets = set()
        for path in paths:
            target = Path(_resolve_path(path, cwd))
            # An edit can remove the symlink that establishes the resolved path.
            targets.update((str(target.absolute()), str(target.resolve())))
        turn_scratch(state).setdefault("_mutation_paths_by_call", {})[str(call_id)] = sorted(targets)


def capture_read_revision(
    tc_id: str,
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
) -> None:
    if fn_name != "Read" or state is None:
        return
    path_arg = fn_args.get("path") or fn_args.get("file_path") or ""
    if not path_arg:
        return
    from tars.agentic.workspace.file_safety import _resolve_path

    resolved_path = Path(_resolve_path(path_arg, cwd)).resolve()
    resolved = str(resolved_path)
    state.setdefault("_read_revisions_by_tool_call", {})[str(tc_id)] = path_revision(
        state, resolved
    )
    if (state.get("_tool_result_queue") is None and not state.get("_remote_execution_required")
            and resolved_path.is_file()):
        scratch = turn_scratch(state)
        scratch.setdefault("_local_file_reads_by_call", {})[str(tc_id)] = resolved
        fingerprint = _file_fingerprint(resolved_path)
        if fingerprint is not None:
            scratch.setdefault("_local_file_fingerprints_by_call", {})[str(tc_id)] = fingerprint
