"""Read range and revision evidence for tool replay and verification."""
from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tars.agentic.tools.tool_batch_read_revision import _MAX_FINGERPRINT_BYTES
from tars.agentic.tools.tool_mutation import MUTATING_TOOLS
from tars.agentic.workspace.read_dedup import path_revision

_EVIDENCE_INVALIDATORS = MUTATING_TOOLS | {
    "browser_screenshot", "ManageMCPServers", "AwaitShell",
}


def _read_range_metadata(
    fn_name: str, fn_args: dict[str, Any], cwd: str, resolve_path: Any,
) -> dict[str, Any]:
    if fn_name != "Read":
        return {}
    path_arg = fn_args.get("path") or fn_args.get("file_path") or ""
    if not isinstance(path_arg, str) or not path_arg:
        return {}
    resolved = str(Path(resolve_path(path_arg, cwd)).resolve())
    start = max(1, int(fn_args.get("start_line") or 1))
    end_raw = fn_args.get("end_line")
    end = int(end_raw) if end_raw is not None else None
    return {"read_path": resolved, "read_start_line": start, "read_end_line": end}


def _range_covers(candidate: dict[str, Any], target: dict[str, Any]) -> bool:
    if candidate.get("read_path") != target.get("read_path"):
        return False
    candidate_start = int(candidate.get("read_start_line") or 1)
    target_start = int(target.get("read_start_line") or 1)
    if candidate_start > target_start:
        return False
    candidate_end = candidate.get("read_end_line")
    target_end = target.get("read_end_line")
    if candidate_end is None:
        return True
    if target_end is None:
        return False
    return int(candidate_end) >= int(target_end)


def _read_entry_has_new_evidence(
    chain: list[dict[str, Any]], entry: dict[str, Any],
) -> bool:
    """Return whether a successful Read adds evidence after an edit failure."""
    output = str(entry.get("output") or "")
    outcome = output.lstrip().upper()
    is_terminal_output = outcome.startswith(
        ("ERROR:", "BLOCKED:", "DUPLICATE", "TIMEOUT:", "EXIT CODE:")
    )
    if not output or is_terminal_output:
        return False
    identity = (
        entry.get("read_path"), entry.get("read_start_line"),
        entry.get("read_end_line"), entry.get("read_revision"), output,
    )
    for prior in chain:
        if prior is entry or prior.get("name") != "Read":
            continue
        prior_identity = (
            prior.get("read_path"), prior.get("read_start_line"),
            prior.get("read_end_line"), prior.get("read_revision"),
            str(prior.get("output") or ""),
        )
        if prior_identity == identity:
            return False
    return True


def _mark_read_range_coverage(chain: list[dict[str, Any]]) -> None:
    reads = [entry for entry in chain if entry.get("name") == "Read" and entry.get("read_path")]
    for entry in reads:
        entry.pop("read_covered_by_call_id", None)
        entry.pop("read_covered_by_artifact_path", None)
        for candidate in reversed(reads):
            if candidate is entry or not candidate.get("call_id"):
                continue
            if not _range_covers(candidate, entry):
                continue
            entry["read_covered_by_call_id"] = str(candidate["call_id"])
            artifact = candidate.get("artifact_path")
            if isinstance(artifact, str) and artifact:
                entry["read_covered_by_artifact_path"] = artifact
            break


def _read_revision_is_current(state: dict[str, Any], entry: dict[str, Any]) -> bool:
    path = entry.get("read_path")
    if not isinstance(path, str) or not path:
        return False
    source_turn = entry.get("turn_id")
    revision = entry.get("read_revision")
    return (
        not entry.get("inherited") and type(source_turn) is int
        and source_turn == state.get("_current_turn_id")
        and type(revision) is int and revision == path_revision(state, path)
    )


def evidence_batch_key(entry: dict[str, Any]) -> tuple:
    return entry.get("turn_id", entry.get("inherited_from_turn_id")), entry.get("iteration")


def invalidates_evidence(entry: dict[str, Any]) -> bool:
    name = entry.get("name")
    return (
        entry.get("execution_status") != "not_executed" and name in _EVIDENCE_INVALIDATORS
        and (name != "Shell" or entry.get("may_mutate") is not False)
    )


def _local_file_unchanged_since_read(read: dict[str, Any]) -> bool:
    if read.get("read_is_local_file") is not True:
        return False
    path_str = read.get("read_path")
    recorded_size = read.get("read_file_size")
    recorded_sha = read.get("read_file_sha256")
    if (
        not isinstance(path_str, str) or not path_str
        or type(recorded_size) is not int or recorded_size < 0
        or recorded_size > _MAX_FINGERPRINT_BYTES
        or not isinstance(recorded_sha, str) or not recorded_sha
    ):
        return False
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path_str, flags)
    except OSError:
        return False
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size != recorded_size:
            return False
        with open(fd, "rb", closefd=False) as fh:
            data = fh.read(recorded_size + 1)
            after = os.fstat(fd)
    except OSError:
        return False
    finally:
        os.close(fd)
    if (
        len(data) != recorded_size
        or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
    ):
        return False
    return hashlib.sha256(data).hexdigest() == recorded_sha


@dataclass
class _Mutations:
    latest: int = -1
    unknown: int = -1
    by_path: dict[str, int] = field(default_factory=dict)

    def record(self, index: int, paths: list[str] | None) -> None:
        self.latest = index
        if paths:
            for path in paths:
                self.by_path[path] = index
        else:
            self.unknown = index

    def latest_for(self, read: dict[str, Any], *, file_unchanged: bool = False) -> int:
        if read.get("read_is_local_file") is True:
            path_hit = self.by_path.get(read["read_path"], -1)
            if file_unchanged:
                return path_hit
            return max(self.unknown, path_hit)
        return self.latest


def current_read_call_ids(state: dict[str, Any]) -> set[str]:
    """Index fresh checkpointed Reads, including mutations in the same batch."""
    mutations = _Mutations()
    by_batch: dict[tuple, _Mutations] = {}
    reads: dict[str, tuple[int, dict[str, Any]]] = {}
    conflicts: set[str] = set()
    for index, entry in enumerate(state.get("_turn_function_chain") or []):
        if not isinstance(entry, dict):
            continue
        if invalidates_evidence(entry):
            paths = entry.get("mutation_paths")
            mutations.record(index, paths)
            by_batch.setdefault(evidence_batch_key(entry), _Mutations()).record(index, paths)
        if entry.get("name") != "Read" or not (call_id := entry.get("call_id")):
            continue
        previous = reads.get(call_id)
        if previous is not None and any(
            previous[1].get(key) != entry.get(key) for key in ("output", "read_path", "read_revision")
        ):
            conflicts.add(call_id)
        reads[call_id] = (index, entry)

    current = set()
    for call_id, (index, read) in reads.items():
        if call_id in conflicts or not _read_revision_is_current(state, read):
            continue
        batch = by_batch.get(evidence_batch_key(read))
        same_batch_unknown = batch is not None and batch.unknown >= 0
        # A command whose effects are unknown (most Shell calls) may have run
        # before or after this Read. Either way, if the file still hashes to what
        # the Read returned, the Read shows the file as it is now, so keep it.
        file_unchanged = (
            (mutations.unknown > index or same_batch_unknown)
            and _local_file_unchanged_since_read(read)
        )
        if (
            mutations.latest_for(read, file_unchanged=file_unchanged) <= index
            and (batch is None or batch.latest_for(read, file_unchanged=file_unchanged) < 0)
        ):
            current.add(call_id)
    return current


def read_entry_is_current(
    state: dict[str, Any], entry: dict[str, Any], *, current_ids: set[str] | None = None,
) -> bool:
    if not _read_revision_is_current(state, entry):
        return False
    if current_ids is None:
        current_ids = current_read_call_ids(state)
    return entry.get("call_id") in current_ids


def stale_read_output(
    state: dict[str, Any], entry: dict[str, Any], *, current_ids: set[str],
) -> str | None:
    """Project a stale receipt without replacing its stored output or call ID."""
    path = entry.get("read_path")
    if entry.get("name") != "Read" or not path or read_entry_is_current(state, entry, current_ids=current_ids):
        return None
    return (
        f"STALE READ EVIDENCE: `{path}` was not verified at the current turn and revision "
        f"(stale call_id={entry['call_id']}). Use a current Read covering the needed lines."
    )
