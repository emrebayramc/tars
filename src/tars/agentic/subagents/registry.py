"""Process-wide registry for background sub-agents.

When `task(..., run_in_background=true)` is called, the runner is spawned on a
background thread and immediately returns a `BackgroundTask` handle. Completion
is signalled to the owning runtime; explicit await remains available for inspection
and authorized continuation of paused work.

Design constraints:
- Process-wide registry (not per-session) — simple, survives session swaps,
  matches Cursor's mental model.
- Hard cap on concurrent background tasks to prevent runaway LLM cost.
- Task-local transcripts retain exact evidence. Structured activity is available
  while the worker runs; the output file is a human-readable handoff log.
- Cancellation is cooperative: it cannot interrupt an active model call or kill a
  remote subprocess, but prevents the runner from dispatching subsequent work.
"""

from __future__ import annotations

import json
import logging
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from copy import copy, deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from tars.agentic.subagents.checkpoint import IncompleteTask, StaleContinuationError, admission_error
from tars.agentic.subagents.exploration_contract import ExplorationResult

_log = logging.getLogger("tars.subagents.registry")

_MAX_CONCURRENT_BG = 4
_OUTPUT_TAIL_BYTES = 8 * 1024
_COMPLETION_WAIT_SECONDS = 3600


@dataclass
class BackgroundTask:
    task_id: str
    subagent_type: str
    prompt: str
    output_file: Path | None
    started_at: float
    status: str = "running"
    finished_at: float | None = None
    result: str | None = None
    error: str | None = None
    thread: threading.Thread | None = field(default=None, repr=False)
    workspace_path: str | None = None
    branch: str | None = None
    owner_session_id: str | None = None
    resume: Callable[[], str] | None = field(default=None, repr=False)
    iterations: int = 0
    completion_event: threading.Event = field(default_factory=threading.Event, repr=False)
    cancellation_event: threading.Event = field(default_factory=threading.Event, repr=False)
    continuation_error: str = ""
    continuation_decisions: list[dict] = field(default_factory=list)
    activity: dict | None = None
    progress_revision: int = 0
    evidence_transcript: tuple[dict, ...] | None = field(default=None, repr=False)
    on_finished: Callable[[BackgroundTask], None] | None = field(default=None, repr=False)
    runner_finished: bool = False


_TASKS: dict[str, BackgroundTask] = {}
_LOCK = threading.Lock()
_CHANGED = threading.Condition(_LOCK)
_OWNER_UNSET = object()


def _running_count() -> int:
    return sum(1 for t in _TASKS.values() if t.status == "running")


def _new_output_file(task_id: str) -> Path:
    fd, path = tempfile.mkstemp(prefix=f"tars-bg-{task_id}-", suffix=".log")
    Path(path).touch()
    import os

    os.close(fd)
    return Path(path)


def register_paused(
    subagent_type: str,
    prompt: str,
    result: IncompleteTask,
    *,
    task_id: str | None = None,
    workspace_path: str | None = None,
    branch: str | None = None,
    cancellation_event: threading.Event | None = None,
    owner_session_id: str | None = None,
    on_finished: Callable[[BackgroundTask], None] | None = None,
) -> BackgroundTask:
    """Retain completed foreground work without consuming a running-task slot."""
    with _LOCK:
        task_id = task_id or "bg-" + uuid.uuid4().hex[:10]
        if task_id in _TASKS:
            raise RuntimeError(f"background task already registered: {task_id}")
        now = time.monotonic()
        task = BackgroundTask(
            task_id=task_id,
            subagent_type=subagent_type,
            prompt=prompt,
            output_file=None,
            started_at=now,
            status="paused",
            finished_at=now,
            result=result,
            workspace_path=workspace_path,
            branch=branch,
            owner_session_id=owner_session_id,
            resume=result.resume,
            iterations=result.iterations,
            cancellation_event=cancellation_event or threading.Event(),
            on_finished=on_finished,
            runner_finished=True,
        )
        task.completion_event.set()
        _TASKS[task_id] = task
        try:
            task.output_file = _new_output_file(task_id)
            task.output_file.write_text(str(result), encoding="utf-8")
        except OSError as exc:
            _log.error("bg %s: failed initializing checkpoint output log: %s", task_id, exc)
        return task


def _finish_worker(task, result, error, *, continuation=None):
    """Publish a result and wake waiters only after this worker's cleanup is done."""
    with _CHANGED:
        if task.thread is not threading.current_thread():
            return
        if task.status != "cancelled":
            if isinstance(error, StaleContinuationError) and continuation is not None:
                task.status = "paused"
                task.continuation_error = str(error)
                if task.continuation_decisions and task.continuation_decisions[-1] == continuation:
                    task.continuation_decisions.pop()
            elif error is not None or result is None:
                task.error = (
                    f"{type(error).__name__}: {error}" if error is not None
                    else "Background worker exited without a terminal result."
                )
                task.status = "failed"
                task.resume = None
                if isinstance(task.result, IncompleteTask):
                    task.result.resume = None
            else:
                task.result = result
                task.status = (
                    "paused" if isinstance(result, IncompleteTask)
                    else "incomplete" if isinstance(result, ExplorationResult)
                    and result.status == "incomplete" else "completed"
                )
                task.resume = result.resume if isinstance(result, IncompleteTask) else None
                if isinstance(result, (IncompleteTask, ExplorationResult)):
                    task.iterations = result.iterations
                task.error = None
                task.continuation_error = ""
            task.finished_at = time.monotonic()
        task.runner_finished = True
        on_finished = task.on_finished
        if task.status in {"completed", "cancelled", "failed", "incomplete"}:
            task.on_finished = None
    try:
        if on_finished is not None:
            on_finished(task)
    finally:
        with _CHANGED:
            task.completion_event.set()
            _CHANGED.notify_all()


def spawn_background(
    subagent_type: str,
    prompt: str,
    runner: Callable[[Path, threading.Event], str],
    *,
    task_id: str | None = None,
    workspace_path: str | None = None,
    branch: str | None = None,
    owner_session_id: str | None = None,
    on_finished: Callable[[BackgroundTask], None] | None = None,
) -> BackgroundTask:
    """Spawn `runner` on a background thread.

    `runner(output_file, cancellation_event)` MUST write its progress to
    `output_file`, cooperatively check the event before new work, and return the
    final summary string. Exceptions are captured into `task.error`.
    Raises `RuntimeError` if the concurrency cap is exceeded.
    """
    with _LOCK:
        if _running_count() >= _MAX_CONCURRENT_BG:
            raise RuntimeError(
                f"background sub-agent cap reached ({_MAX_CONCURRENT_BG} running). "
                "Await one with await_task(task_id) before spawning another."
            )
        task_id = task_id or "bg-" + uuid.uuid4().hex[:10]
        if task_id in _TASKS:
            raise RuntimeError(f"background task already registered: {task_id}")
        output_file = _new_output_file(task_id)
        task = BackgroundTask(
            task_id=task_id,
            subagent_type=subagent_type,
            prompt=prompt,
            output_file=output_file,
            started_at=time.monotonic(),
            workspace_path=workspace_path,
            branch=branch,
            owner_session_id=owner_session_id,
            on_finished=on_finished,
        )
        _TASKS[task_id] = task

    def _target() -> None:
        result, failure = None, None
        try:
            output_file.write_text(
                f"# tars background sub-agent\n"
                f"task_id: {task_id}\n"
                f"subagent_type: {subagent_type}\n"
                f"started_at: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n"
                f"prompt: {prompt[:500]}\n"
                f"---\n",
                encoding="utf-8",
            )
            result = runner(output_file, task.cancellation_event)
            try:
                with output_file.open("a", encoding="utf-8") as fh:
                    fh.write("\n---\nfinal result:\n")
                    fh.write(result)
            except OSError as exc:
                _log.error("bg %s: failed appending result to %s: %s", task_id, output_file, exc)
        except Exception as exc:
            failure = exc
            _log.exception("bg %s crashed", task_id)
            try:
                with output_file.open("a", encoding="utf-8") as fh:
                    fh.write(f"\n---\nERROR: {type(exc).__name__}: {exc}\n")
            except OSError as log_error:
                _log.error("bg %s: failed appending error to %s: %s", task_id, output_file, log_error)
        finally:
            _finish_worker(task, result, failure)

    thread = threading.Thread(target=_target, name=f"tars-{task_id}", daemon=True)
    with _LOCK:
        if task.status != "cancelled":
            task.thread = thread
            thread.start()
    return task


def get_task(task_id: str) -> BackgroundTask | None:
    with _LOCK:
        return _TASKS.get(task_id)


def list_tasks() -> list[BackgroundTask]:
    with _LOCK:
        return list(_TASKS.values())


def publish_task_activity(task_id, owner_session_id, cancellation_event, activity, transcript, *, changed):
    with _CHANGED:
        task = _TASKS.get(task_id)
        if (task is None or task.status != "running" or task.cancellation_event.is_set()
                or task.owner_session_id != owner_session_id
                or task.cancellation_event is not cancellation_event
                or task.thread is not threading.current_thread()):
            return
        task.activity = deepcopy(activity)
        task.evidence_transcript = tuple(transcript)
        task.iterations = activity["iteration"]
        if changed:
            task.progress_revision += 1
            _CHANGED.notify_all()


def cancel_task(
    task_id: str, *, running_only: bool = False, owner_session_id: object = _OWNER_UNSET,
) -> bool:
    with _LOCK:
        task = _TASKS.get(task_id)
        if not task or task.status not in {"running", "paused"}:
            return False
        if running_only and task.status != "running":
            return False
        if owner_session_id is not _OWNER_UNSET and task.owner_session_id != owner_session_id:
            return False
        task.cancellation_event.set()
        task.status = "cancelled"
        task.resume = None
        if isinstance(task.result, IncompleteTask):
            # Keep the receipt/transcript, not the closure holding the child runtime alive.
            task.result.resume = None
        if task.runner_finished:
            task.on_finished = None
        task.finished_at = time.monotonic()
        task.completion_event.set()
        _CHANGED.notify_all()
    return True


def await_task(
    task_id: str,
    block_until_ms: int | None = 30_000,
    *,
    include_output: bool = True,
    continuation: dict | None = None,
    evidence_exchange: int | None = None,
    evidence_field: str = "output",
    evidence_start: int = 0,
    evidence_length: int = 12000,
    turn_scope: tuple[object, object] | None = None,
    wait_guard: Callable[[], None] | None = None,
    after_progress_revision: int | None = None,
) -> dict[str, object]:
    """Wait for completion up to the runtime ceiling, or return a bounded snapshot."""
    task = get_task(task_id)
    if not task:
        return {"ok": False, "error": f"unknown task_id: {task_id}"}
    from tars.agentic.subagents.await_contract import task_actions

    # Keep direct registry callers on the same read-only contract as the dispatcher.
    if evidence_exchange is not None:
        if "inspect" not in task_actions(task)["available_actions"]:
            return {
                "ok": False, "task_id": task_id, **task_actions(task),
                "error_code": "evidence_unavailable",
                "error": "This task has no retained evidence exchange to inspect.",
                "next_request": {"task_id": task_id, "action": {"kind": "status"}},
            }
        from tars.agentic.subagents.task_evidence import inspect_task_evidence

        return inspect_task_evidence(
            task, evidence_exchange, evidence_field, evidence_start, evidence_length,
        )

    if task.status == "paused" and continuation is not None:
        _resume_task(task, continuation, turn_scope=turn_scope)
    deadline = time.monotonic() + (
        max(0, block_until_ms) / 1000.0
        if block_until_ms is not None else _COMPLETION_WAIT_SECONDS
    )
    activity_changed = False
    while task.status == "running" and time.monotonic() < deadline:
        if wait_guard is not None:
            wait_guard()
        if task.completion_event.is_set():
            if task.status != "running":
                break
            return {
                "ok": False, "task_id": task_id,
                "error": "Background worker signalled completion without a terminal status.",
            }
        remaining = deadline - time.monotonic()
        with _CHANGED:
            if (after_progress_revision is not None
                    and task.progress_revision > after_progress_revision):
                activity_changed = True
                break
            _CHANGED.wait(min(0.5, max(0, remaining)))
    if wait_guard is not None:
        wait_guard()

    with _LOCK:
        task = copy(task)
    elapsed = (task.finished_at or time.monotonic()) - task.started_at
    snapshot: dict[str, object] = {
        "ok": True,
        "task_id": task.task_id,
        **task_actions(task),
        "subagent_type": task.subagent_type,
        "status": task.status,
        "elapsed_seconds": round(elapsed, 2),
        "output_file": str(task.output_file) if task.output_file is not None else None,
        "workspace": {"path": task.workspace_path, "branch": task.branch}
        if task.workspace_path and task.branch
        else None,
    }
    snapshot["progress_revision"] = task.progress_revision
    if task.activity is not None:
        snapshot["activity"] = deepcopy(task.activity)
    if activity_changed and task.status == "running":
        snapshot["wake_reason"] = "activity_changed"
        snapshot["hint"] = (
            "Child is still running. Assess the source-linked activity; "
            "wait for useful work, inspect evidence, or cancel before taking over."
        )
    elif task.status == "running" and block_until_ms is None:
        snapshot["wait_timed_out"] = True
        snapshot["hint"] = "The background task is still running; no result was inferred."
    if not include_output:
        pass  # Runtime delivery uses the retained result, not the redundant log.
    elif task.output_file is None:
        snapshot["output_tail"] = "(output log unavailable; result retained in memory)"
        snapshot["output_truncated"] = False
    else:
        try:
            size = task.output_file.stat().st_size
            if size > _OUTPUT_TAIL_BYTES:
                with task.output_file.open("rb") as fh:
                    fh.seek(size - _OUTPUT_TAIL_BYTES)
                    snapshot["output_tail"] = fh.read().decode("utf-8", errors="replace")
                snapshot["output_truncated"] = True
            else:
                snapshot["output_tail"] = task.output_file.read_text(encoding="utf-8", errors="replace")
                snapshot["output_truncated"] = False
        except OSError as exc:
            snapshot["output_tail"] = f"(failed to read {task.output_file}: {exc})"
            snapshot["output_truncated"] = False

    if isinstance(task.result, ExplorationResult) and task.status != "cancelled":
        from tars.agentic.subagents.receipt_projection import project_exploration_receipt

        snapshot["exploration"] = project_exploration_receipt(json.loads(task.result))
    if task.status in {"completed", "paused", "incomplete", "cancelled"}:
        snapshot["result"] = (
            snapshot["exploration"].get("summary", "")
            if "exploration" in snapshot else str(task.result or "")
        )
        snapshot["resumable"] = task.status == "paused" and not getattr(
            task.result, "continuation_error", ""
        )
        snapshot["iterations"] = task.iterations
        if isinstance(task.result, IncompleteTask) and task.result.transcript is not None:
            snapshot["evidence_exchanges"] = (len(task.result.transcript) - 1) // 2
            snapshot["evidence_retrieval"] = (
                "Use AwaitShell action.kind=inspect with a 1-based exchange to inspect "
                "the task-local transcript while its runtime remains available."
            )
        if task.status == "paused":
            snapshot["continuation_error"] = (
                getattr(task.result, "continuation_error", "") or task.continuation_error
            )
            snapshot["hint"] = (
                "Resume only when the observed result supports the proposed next approach. "
                "State what changed or did not change in continuation.progress, and the concrete "
                "next approach in remaining_work; checkpoint_iterations must match iterations. "
                "Recycled evidence alone is not implementation. Waiting does not resume."
            )
    if task.status == "failed":
        snapshot["error"] = task.error or "(no error message)"
    elif task.status == "cancelled":
        snapshot["error"] = (
            "task was cancelled; an in-flight tool may still have run"
        )
    return snapshot


def _resume_task(
    task: BackgroundTask, continuation: dict | None = None, *,
    turn_scope: tuple[object, object] | None = None,
) -> None:
    """Admit a checkpoint-specific progress decision, never an ordinary wait."""
    with _LOCK:
        if task.status != "paused" or task.resume is None:
            return
        if not task.completion_event.is_set():
            task.continuation_error = "Previous task segment is still finalizing; inspect status before resuming."
            return
        error = getattr(task.result, "continuation_error", "") or admission_error(
            task.iterations, continuation
        )
        if (
            not error
            and task.continuation_decisions
            and continuation == task.continuation_decisions[-1]
        ):
            error = "Continuation decision already consumed."
        if error:
            task.continuation_error = error
            return
        if _running_count() >= _MAX_CONCURRENT_BG:
            task.continuation_error = (
                "Background concurrency allowance is full; decision not consumed."
            )
            return
        task.continuation_decisions.append(dict(continuation))
        task.continuation_error = ""
        resume = task.resume
        accepts_decision = getattr(task.result, "accepts_decision", False)
        accepts_scope = getattr(task.result, "accepts_scope", False)
        task.status = "running"
        task.finished_at = None
        task.completion_event.clear()

    def run() -> None:
        result, failure = None, None
        try:
            if accepts_scope:
                result = resume(continuation, turn_scope)
            else:
                result = resume(continuation) if accepts_decision else resume()
            if task.output_file is None:
                return
            try:
                with task.output_file.open("a", encoding="utf-8") as output:
                    output.write("\n---\ncontinuation result:\n" + str(result))
            except OSError as exc:
                _log.error(
                    "bg %s: failed appending continuation result to %s: %s",
                    task.task_id,
                    task.output_file,
                    exc,
                )
        except StaleContinuationError as exc:
            failure = exc
        except Exception as exc:
            failure = exc
            _log.exception("bg %s continuation crashed", task.task_id)
        finally:
            _finish_worker(task, result, failure, continuation=continuation)

    with _LOCK:
        if task.status != "cancelled":
            task.runner_finished = False
            task.thread = threading.Thread(target=run, name=f"tars-{task.task_id}", daemon=True)
            task.thread.start()


def reset_for_tests() -> None:
    """Test-only: clear the registry."""
    with _LOCK:
        _TASKS.clear()


__all__ = [
    "BackgroundTask",
    "await_task",
    "cancel_task",
    "get_task",
    "list_tasks",
    "register_paused",
    "reset_for_tests",
    "spawn_background",
]
