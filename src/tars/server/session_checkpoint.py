"""Coalesced session checkpoint scheduling and compact remote-tool journaling."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

from tars.agentic.tools.interrupted_local_calls import STARTED_LOCAL_CALLS
from tars.server import postgres_checkpoint
from tars.server.approval_admission_recovery import APPROVAL_STARTED_UID, UNSTARTED_APPROVAL, unstarted_approval_uid

_log = logging.getLogger(__name__)

_REMOTE_RECOVERY_KEYS = (
    "_current_turn_id",
    "_current_turn_uid",
    "_objective_result_origins",
    "_objective_result_observations",
    "_execution_budget",
    "_pending_user_text",
    # Where this turn's tools run. A resumed turn must not move them to the server.
    "_remote_execution_required",
    "_remote_executor_tools",
    "_remote_executor_tools_turn_uid",
    "_tool_calls_pending",
    "_remote_tool_leases",
    "_tool_result_inbox",
    "_tool_outbox_turn_id",
    "_tool_outbox_dispatched_at",
    "_remote_tool_execution_by_turn",
    "_turn_in_flight",
    "_turn_token",
)

_BACKGROUND_RECOVERY_KEYS = (
    "_background_task_ids",
    "_background_task_receipts",
    "_task_workspace_receipts",
    "_background_delivery_scope",
    "_accepted_background_receipts",
    "_background_exploration_evidence",
)

_checkpoint_condition = threading.Condition()
_pending_checkpoints: dict[
    tuple[str, str],
    tuple[dict[str, Any], float, Callable[[dict[str, Any]], None]],
] = {}
_checkpoint_worker_started = False
_CHECKPOINT_COALESCE_SEC = 0.05
_journal_sync_condition = threading.Condition()
_pending_journal_syncs: set[Path] = set()
_journal_sync_worker_started = False


def _journal_sync_worker() -> None:
    while True:
        with _journal_sync_condition:
            while not _pending_journal_syncs:
                _journal_sync_condition.wait()
            path = _pending_journal_syncs.pop()
        try:
            # "r+" never creates the file, so a journal removed by a committed
            # checkpoint snapshot is a real miss instead of an empty recreation.
            with path.open("r+", encoding="utf-8") as handle:
                os.fsync(handle.fileno())
        except FileNotFoundError:
            # A checkpoint snapshot committed and removed this obsolete journal.
            continue
        except OSError:
            _log.exception("asynchronous checkpoint journal sync failed for %s", path)


def schedule_checkpoint_journal_sync(path: Path) -> None:
    """Durably sync a journal append without delaying remote-tool delivery."""
    global _journal_sync_worker_started
    with _journal_sync_condition:
        _pending_journal_syncs.add(path)
        if not _journal_sync_worker_started:
            threading.Thread(
                target=_journal_sync_worker,
                daemon=True,
                name="tars-session-journal-sync",
            ).start()
            _journal_sync_worker_started = True
        _journal_sync_condition.notify()


def checkpoint_journal_path(session_file: Path) -> Path:
    return session_file.with_suffix(".checkpoint.jsonl")


def checkpoint_generation(state: dict[str, Any]) -> int:
    generation = state.get("_checkpoint_generation")
    return generation if isinstance(generation, int) and generation >= 0 else 0


def checkpoint_journal_sequence(state: dict[str, Any]) -> int:
    sequence = state.get("_checkpoint_journal_sequence")
    return sequence if isinstance(sequence, int) and sequence >= 0 else 0


def _checkpoint_journal_mount_diagnostics(parent: Path) -> dict[str, Any]:
    """Identify the mounted filesystem containing ``parent`` when Linux exposes it."""
    try:
        mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    except OSError as exc:
        return {"mount_info_error": repr(exc)}

    parent_text = str(parent)
    mount: tuple[str, str, str] | None = None
    for line in mountinfo.splitlines():
        fields = line.split()
        try:
            separator = fields.index("-")
            mount_point = fields[4].replace(r"\040", " ")
            filesystem_type, source = fields[separator + 1 : separator + 3]
        except (ValueError, IndexError):
            continue
        if parent_text == mount_point or parent_text.startswith(f"{mount_point}/"):
            if mount is None or len(mount_point) > len(mount[0]):
                mount = mount_point, filesystem_type, source
    if mount is None:
        return {"mount_point": None}
    mount_point, filesystem_type, source = mount
    return {
        "mount_point": mount_point,
        "mount_filesystem_type": filesystem_type,
        "mount_source": source,
    }


def _checkpoint_journal_storage_diagnostics(path: Path) -> dict[str, Any]:
    """Return best-effort parent and mount state without obscuring an I/O failure."""
    parent = path.parent
    diagnostics: dict[str, Any] = {
        "journal_path": str(path),
        "parent_path": str(parent),
    }
    try:
        parent_stat = parent.stat()
    except OSError as exc:
        diagnostics.update(parent_exists=False, parent_stat_error=repr(exc))
    else:
        diagnostics.update(
            parent_exists=True,
            parent_is_directory=parent.is_dir(),
            parent_device=parent_stat.st_dev,
            parent_inode=parent_stat.st_ino,
        )
        try:
            filesystem = os.statvfs(parent)
        except OSError as exc:
            diagnostics["filesystem_stat_error"] = repr(exc)
        else:
            diagnostics["filesystem_id"] = filesystem.f_fsid

    diagnostics.update(_checkpoint_journal_mount_diagnostics(parent))
    try:
        diagnostics["parent_is_mount"] = os.path.ismount(parent)
    except OSError as exc:
        diagnostics["parent_mount_check_error"] = repr(exc)
    return diagnostics


def append_checkpoint_journal(
    *,
    session_file: Path,
    session_id: str,
    state: dict[str, Any],
    event: dict[str, Any],
    save_lock: threading.Lock,
) -> int:
    """Append a recovery record and return its sequence without mutating the input."""
    path = checkpoint_journal_path(session_file)
    started = time.monotonic()
    try:
        if not postgres_checkpoint.enabled():
            path.parent.mkdir(parents=True, exist_ok=True)
        with save_lock:
            sequence = checkpoint_journal_sequence(state) + 1
            kind = event.get("kind")
            incremental = kind in {
                "turn_started", "turn_progress", "turn_steering",
                "background_delivery", "pr_work_scope", "session_message",
                "remote_dispatch", "remote_results", "remote_tool_leases",
                "remote_tool_lease_renewal", "remote_tool_dispatch_observation",
                "objective_result_dispatch",
                "objective_result_observation",
            } and (kind != "remote_dispatch" or isinstance(event.get("batch"), list))
            from tars.server.remote_tool_inbox_state import (
                REMOTE_TOOL_STATE_KEYS,
                snapshot_remote_tool_state,
            )

            remote_state = snapshot_remote_tool_state(state)
            recovery_state = {}
            for key in _REMOTE_RECOVERY_KEYS:
                if incremental and key in {
                    "_objective_result_origins", "_objective_result_observations",
                    "_remote_tool_execution_by_turn",
                }:
                    continue
                if key in REMOTE_TOOL_STATE_KEYS:
                    if key in remote_state:
                        recovery_state[key] = remote_state[key]
                elif key in state:
                    recovery_state[key] = deepcopy(state[key])
            record = {
                "snapshot_generation": checkpoint_generation(state),
                "journal_sequence": sequence,
                "event": deepcopy(event),
                "state": recovery_state,
            }
            from tars.agentic.objective.objective_result_fence import safe_observations, safe_origin

            if incremental:
                record["journal_version"] = 2
                if kind == "objective_result_dispatch" and STARTED_LOCAL_CALLS in state:
                    record["state"][STARTED_LOCAL_CALLS] = deepcopy(state[STARTED_LOCAL_CALLS])
                if kind == "background_delivery":
                    record["state"].update({
                        key: deepcopy(state[key]) for key in _BACKGROUND_RECOVERY_KEYS
                        if key in state
                    })
                call_ids = (
                    [call.get("call_id") for call in event["batch"] if isinstance(call, dict)]
                    if kind == "remote_dispatch" else event.get("call_ids", [])
                    if kind == "objective_result_dispatch" else []
                )
                origins = state.get("_objective_result_origins") or {}
                updates = {
                    call_id: safe_origin(origins[call_id])
                    for call_id in call_ids if isinstance(call_id, str) and call_id in origins
                }
                if updates:
                    record["state"]["_objective_result_origins"] = updates
                telemetry = state.get("_remote_tool_execution_by_turn")
                turn_id = event.get("turn_id", state.get("_current_turn_id"))
                turn_key = str(turn_id) if turn_id is not None else "unknown"
                if isinstance(telemetry, dict) and turn_key in telemetry:
                    record["state"]["_remote_tool_execution_by_turn"] = {
                        turn_key: deepcopy(telemetry[turn_key]),
                    }
                if kind in {"turn_started", "turn_progress"}:
                    if "_turn_evidence_rounds" in state:
                        record["state"]["_turn_evidence_rounds"] = deepcopy(
                            state["_turn_evidence_rounds"]
                        )
                    for field in ("_tool_evidence_by_turn", "_turn_evidence_rounds_by_turn"):
                        by_turn = state.get(field)
                        if isinstance(by_turn, dict) and turn_key in by_turn:
                            record["state"][field] = {turn_key: deepcopy(by_turn[turn_key])}
            else:
                origins = record["state"].get("_objective_result_origins")
                if origins is not None:
                    record["state"]["_objective_result_origins"] = {
                        key: safe_origin(origin) for key, origin in origins.items()
                    }
                observations = record["state"].get("_objective_result_observations")
                if observations is not None:
                    record["state"]["_objective_result_observations"] = safe_observations(
                        observations
                    )
            if kind == "objective_result_observation":
                record["event"] = safe_observations([record["event"]])[0]
                if incremental:
                    record["state"]["_objective_result_observations"] = [
                        {key: value for key, value in record["event"].items() if key != "kind"}
                    ]
            elif record["event"].get("origin") is not None:
                record["event"]["origin"] = safe_origin(record["event"]["origin"])
            encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            encoded_at = time.monotonic()
            if postgres_checkpoint.enabled():
                postgres_checkpoint.append(
                    session_id, record["snapshot_generation"], record
                )
                flushed_at = time.monotonic()
            else:
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(encoded)
                    handle.flush()
                    flushed_at = time.monotonic()
                    if (
                        event.get(APPROVAL_STARTED_UID) or state.get("_objective_result_origins")
                        or str(kind or "").startswith("objective_result_")
                        or kind in {"background_delivery", "turn_steering", "pr_work_scope", "session_message",
                                    "remote_dispatch", "remote_tool_leases", "remote_results"}
                    ):
                        os.fsync(handle.fileno())
            finished_at = time.monotonic()
    except OSError:
        _log.exception(
            "checkpoint journal append failed for session %s; storage=%s",
            session_id,
            _checkpoint_journal_storage_diagnostics(path),
        )
        raise
    if finished_at - started > 1:
        _log.warning(
            "checkpoint journal slow: prepare_ms=%.1f write_ms=%.1f sync_ms=%.1f bytes=%d kind=%s",
            (encoded_at - started) * 1000,
            (flushed_at - encoded_at) * 1000,
            (finished_at - flushed_at) * 1000,
            len(encoded),
            kind,
        )
    if not postgres_checkpoint.enabled():
        schedule_checkpoint_journal_sync(path)
    return sequence


def replay_checkpoint_journal(
    *, session_file: Path, session_id: str, state: dict[str, Any]
) -> None:
    path = checkpoint_journal_path(session_file)
    snapshot_generation = checkpoint_generation(state)
    snapshot_sequence = state.get("_checkpoint_journal_sequence")
    records: list[dict[str, Any]] = []
    try:
        journal_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        journal_text = ""
    # Not splitlines(): JSON strings may hold U+2028 and other Unicode line breaks.
    for raw_line in journal_text.split("\n"):
        if not raw_line.strip():
            continue
        try:
            record = json.loads(raw_line)
        except ValueError:
            _log.warning("session checkpoint journal has malformed tail for %s", session_id)
            break
        records.append(record)
    if postgres_checkpoint.enabled():
        records.extend(postgres_checkpoint.records(
            session_id, snapshot_generation,
            include_previous=isinstance(snapshot_sequence, int),
        ))
    for record in records:
        if not isinstance(record, dict):
            continue
        record_generation = record.get("snapshot_generation")
        sequence = record.get("journal_sequence")
        if isinstance(snapshot_sequence, int):
            if (not isinstance(sequence, int) or sequence <= snapshot_sequence
                    or record_generation not in {snapshot_generation, snapshot_generation - 1}):
                continue
        elif record_generation is None:
            if snapshot_generation != 0:
                continue
        elif not isinstance(record_generation, int) or record_generation != snapshot_generation:
            continue
        recovery_state = record.get("state")
        if not isinstance(recovery_state, dict):
            continue
        if isinstance(sequence, int):
            state["_checkpoint_journal_sequence"] = max(
                checkpoint_journal_sequence(state), sequence,
            )
        incremental = record.get("journal_version") == 2
        recovery_keys = (
            *_REMOTE_RECOVERY_KEYS, *_BACKGROUND_RECOVERY_KEYS,
            "_turn_evidence_rounds", "_tool_evidence_by_turn",
            "_turn_evidence_rounds_by_turn", STARTED_LOCAL_CALLS,
        )
        for key in recovery_keys:
            if key in recovery_state:
                if incremental and key in {
                    "_objective_result_origins", "_remote_tool_execution_by_turn",
                    "_tool_evidence_by_turn", "_turn_evidence_rounds_by_turn",
                }:
                    state.setdefault(key, {}).update(recovery_state[key])
                elif incremental and key == "_objective_result_observations":
                    state.setdefault(key, []).extend(recovery_state[key])
                else:
                    state[key] = recovery_state[key]
        from tars.server.remote_result_observations import replay_result_observations

        replay_result_observations(state, record.get("event"))
        from tars.turn_steering import apply_steering_event

        event = record.get("event")
        if isinstance(event, dict):
            from tars.agentic.pull_requests.pr_scope_persistence import apply_pr_scope_changes, pr_scope_event_changes

            if (changes := pr_scope_event_changes(event)) is not None:
                apply_pr_scope_changes(state, changes)
        apply_steering_event(state, event)
        from tars.server.session_messaging import apply_session_message_event

        apply_session_message_event(state, event)
        if isinstance(event, dict) and event.get(APPROVAL_STARTED_UID) and (
            event[APPROVAL_STARTED_UID] == unstarted_approval_uid(state)
        ):
            state.pop(UNSTARTED_APPROVAL, None)


def _checkpoint_worker() -> None:
    while True:
        with _checkpoint_condition:
            while not _pending_checkpoints:
                _checkpoint_condition.wait()
            key, (state, due_at, persist) = min(
                _pending_checkpoints.items(), key=lambda item: item[1][1]
            )
            remaining = due_at - time.monotonic()
            if remaining > 0:
                _checkpoint_condition.wait(remaining)
                continue
            current = _pending_checkpoints.get(key)
            if current is None or current[0] is not state or current[1] != due_at:
                continue
            _pending_checkpoints.pop(key, None)
        try:
            persist(state)
        except Exception:
            _log.exception("asynchronous session checkpoint failed for %s", key[1])


def schedule_checkpoint(
    *,
    key: tuple[str, str],
    state: dict[str, Any],
    persist: Callable[[dict[str, Any]], None],
) -> None:
    global _checkpoint_worker_started
    due_at = time.monotonic() + _CHECKPOINT_COALESCE_SEC
    with _checkpoint_condition:
        _pending_checkpoints[key] = (state, due_at, persist)
        if not _checkpoint_worker_started:
            threading.Thread(
                target=_checkpoint_worker,
                daemon=True,
                name="tars-session-checkpoint",
            ).start()
            _checkpoint_worker_started = True
        _checkpoint_condition.notify()


def cancel_checkpoint(key: tuple[str, str]) -> None:
    with _checkpoint_condition:
        _pending_checkpoints.pop(key, None)
