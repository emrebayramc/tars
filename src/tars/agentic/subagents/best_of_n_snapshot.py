"""Portable snapshot operations sent to the checkout owner, not run on backend paths.

The checkout needs Python 3 and diff. Missing tools or failed operations produce
failed checkout receipts rather than a fallback to the backend filesystem.
"""
from __future__ import annotations

from typing import Any

from tars.agentic.workspace.checkout_executor import run_checkout_command
from tars.server.remote_tool_inbox import require_remote_tool_dispatch

# A self-contained stdlib program: the IDE need not have the TARS package installed.
_SNAPSHOT_PROGRAM = r'''
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

operation, source, destination, exclusions, limit = sys.argv[1:]
source, destination = Path(source), Path(destination)
exclusions, limit = json.loads(exclusions), int(limit)

def tracked_paths(root):
    output = subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=root)
    return [Path(os.fsdecode(name)) for name in output.split(b"\0") if name]


def protect_ancestors(paths):
    protected = set()
    for path in paths:
        protected.add(path)
        protected.update(path.parents)
    return protected


def copy_tree(source, destination, protected, clear=False, measure_only=False):
    def ignored(directory, names):
        relative = Path(directory).relative_to(source)
        result = []
        for name in names:
            candidate = relative / name
            # Tracked descendants keep an excluded directory traversable, but
            # unrelated generated siblings must still be excluded.
            if name == ".git" or (candidate not in protected and any(
                fnmatch.fnmatchcase(part, ex) for part in candidate.parts for ex in exclusions
            )):
                result.append(name)
        return result

    size = 0
    for directory, directories, files in os.walk(source):
        excluded = set(ignored(directory, directories + files))
        directories[:] = [name for name in directories if name not in excluded]
        for name in directories + files:
            if name in excluded:
                continue
            info = (Path(directory) / name).lstat()
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)
                    or stat.S_ISLNK(info.st_mode)):
                raise RuntimeError("Unsupported snapshot file: " + name)
            if not stat.S_ISDIR(info.st_mode):
                size += info.st_size
            if size > limit:
                raise RuntimeError("Workspace snapshot exceeds byte limit: " + str(limit))
    if measure_only:
        return
    # Remove HEAD files too: an overlay alone would resurrect user deletions.
    if clear:
        for entry in destination.iterdir():
            if entry.name == ".git":
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    shutil.copytree(source, destination, symlinks=True, ignore=ignored, dirs_exist_ok=True)


if operation in {"measure", "copy"}:
    root = Path(subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], cwd=source, text=True,
    ).rstrip("\n")).resolve()
    relative_cwd = source.resolve().relative_to(root)
    source = root
    if operation == "copy":
        if not destination.is_dir() or source == destination.resolve():
            raise RuntimeError(
                "Snapshot requires distinct existing source and destination directories"
            )
        if not (destination / ".git").is_file():
            raise RuntimeError("Snapshot destination must be an allocated Git worktree")
    else:
        # Git materializes HEAD before we restore the dirty snapshot. Account for
        # tracked files deleted locally too, without checking out their contents.
        entries = subprocess.check_output(["git", "ls-tree", "-rlz", "HEAD"], cwd=source)
        head_size = 0
        for entry in entries.split(b"\0"):
            fields = entry.partition(b"\t")[0].split()
            if fields and fields[1] == b"blob":
                head_size += int(fields[3])
                if head_size > limit:
                    raise RuntimeError("Workspace snapshot exceeds byte limit: " + str(limit))
    copy_tree(source, destination, protect_ancestors(tracked_paths(source)),
              clear=operation == "copy", measure_only=operation == "measure")
    print(json.dumps(relative_cwd.as_posix()))
elif operation == "diff":
    # The frozen baseline also protects staged additions absent from its HEAD
    # index. New tracked files in the attempt remain visible in excluded paths.
    paths = tracked_paths(destination)
    for directory, directories, files in os.walk(source):
        directories[:] = [name for name in directories if name != ".git"]
        paths.extend((Path(directory) / name).relative_to(source)
                     for name in directories + files if name != ".git")
    protected = protect_ancestors(paths)
    # diff's basename exclusions cannot express tracked exceptions. Filter a
    # bounded comparison tree instead, without modifying the retained attempt.
    with tempfile.TemporaryDirectory(prefix="tars-bestofn-diff-") as temporary, \
            tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        filtered = Path(temporary) / "attempt"
        copy_tree(destination, filtered, protected)
        command = ["diff", "-ruN", "--no-dereference", "--exclude", ".git",
                   str(source), str(filtered)]
        result = subprocess.run(command, stdout=output, stderr=errors, timeout=60)
        if result.returncode not in (0, 1):
            errors.seek(0)
            raise RuntimeError(errors.read(4000).decode("utf-8", errors="replace"))
        length = output.tell()
        output.seek(0)
        text = output.read(32000).decode("utf-8", errors="replace")
        sys.stdout.write(text.replace(str(filtered), str(destination)))
        if length > 32000:
            print("\n(... diff truncated, " + str(length - 32000) + " more bytes)")
else:
    raise RuntimeError("Unknown snapshot operation: " + operation)
'''


def snapshot_operation(
    operation: str, source: str, destination: str, exclusions: tuple[str, ...],
    limit: int, state: dict[str, Any] | None,
) -> str:
    import json

    if state is not None:
        require_remote_tool_dispatch(state)
    receipt = run_checkout_command(
        ["python3", "-c", _SNAPSHOT_PROGRAM, operation, source, destination,
         json.dumps(exclusions), str(limit)], source, state, timeout=120,
        read_only=operation in {"measure", "diff"},
    )
    if receipt["returncode"] != 0:
        raise RuntimeError(
            f"best_of_n {operation} failed for {destination}: "
            f"{receipt['stderr'] or receipt['stdout']}"
        )
    return receipt["stdout"]
