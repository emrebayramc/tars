"""Session-owned workspace receipts and explicit, non-destructive release."""
from __future__ import annotations

import json
from pathlib import PurePath
from threading import Lock, current_thread

_RECEIPTS_LOCK = Lock()
_STOPPED_STATUSES = frozenset({"completed", "cancelled", "failed", "incomplete"})


def _store_record(state, record, *, checkpoint=True):
    with _RECEIPTS_LOCK:
        records = state.get("_task_workspace_receipts") or {}
        previous = records.get(record["task_id"]) or {}
        if previous.get("status") == "released" and record.get("status") != "released":
            return
        state["_task_workspace_receipts"] = {**records, record["task_id"]: record}
    if checkpoint:
        _checkpoint(state)


def record_workspace(state, task_id, workspace, cwd, *, status="allocated"):
    if state is None or workspace is None:
        return
    _store_record(state, {
        "task_id": task_id, "owner_session_id": state.get("session_id") or state.get("id"),
        "path": workspace.path, "branch": workspace.branch, "source": cwd,
        "status": status,
    })


def record_workspace_completion(state, task, *, checkpoint=True):
    record = (state.get("_task_workspace_receipts") or {}).get(task.task_id)
    if (record is None or record.get("status") == "released"
            or task.owner_session_id != record.get("owner_session_id")
            or task.workspace_path != record.get("path") or task.branch != record.get("branch")):
        return
    # Cancellation publishes status before a running worker has finished.
    if task.thread is not None and task.thread.is_alive() and not task.runner_finished:
        return
    if task.status in _STOPPED_STATUSES and record.get("status") != task.status:
        _store_record(state, {**record, "status": task.status}, checkpoint=checkpoint)


def _checkpoint(state):
    journal = state.get("_session_journal")
    if callable(journal):
        journal({"kind": "background_delivery", "turn_id": state.get("_current_turn_id")})


def project_workspace_lifecycle(state, receipt):
    record = ((state or {}).get("_task_workspace_receipts") or {}).get(receipt.get("task_id"))
    if not record or record.get("status") == "released":
        if "available_actions" in receipt:
            receipt["available_actions"] = [
                action for action in receipt["available_actions"] if action != "release_workspace"
            ]
    if record and isinstance(receipt.get("workspace"), dict):
        receipt["workspace"] = {**receipt["workspace"], "lifecycle": record["status"]}
        if record.get("retained_reason"):
            receipt["workspace"]["retained_reason"] = record["retained_reason"]
        if record.get("release_blocker"):
            receipt["workspace"]["release_blocker"] = record["release_blocker"]
    return receipt


def release_task_workspace(task_id, state, *, turn_ref=None):
    from tars.agentic.subagents.registry import get_task
    from tars.agentic.subagents.worktrees import IsolatedWorktree, release_isolated_worktree

    if (state is None or state.get("_mode", state.get("chat_mode", "execute")) != "execute"
            or state.get("_review_task")):
        return {"ok": False, "error": "Workspace release requires execute mode."}
    scope = (state.get("_current_turn_uid"), state.get("_current_turn_id"), state.get("_turn_token"))

    def check_scope():
        from tars.server.remote_tool_inbox import RemoteToolWaitCancelledError, require_remote_tool_dispatch

        require_remote_tool_dispatch(state)
        if ((state.get("_current_turn_uid"), state.get("_current_turn_id"), state.get("_turn_token"))
                != scope or turn_ref is not None and state.get("_turn_token") != turn_ref):
            raise RemoteToolWaitCancelledError("Workspace release turn was superseded")

    check_scope()
    task = get_task(task_id)
    if task is not None:
        if task.owner_session_id != (state.get("session_id") or state.get("id")):
            return {"ok": False, "error": "Task belongs to a different session."}
        if task.status not in _STOPPED_STATUSES:
            return {"ok": False, "error": "Task has not finished; its workspace is retained."}
        worker = task.thread
        if worker is current_thread():
            return {"ok": False, "error": "A task cannot release its own active checkout."}
        # Cancellation signals completion before the worker has stopped. Keep the
        # explicit release call open until exit, with the original turn still owning it.
        while worker is not None and worker.is_alive():
            check_scope()
            worker.join(0.1)
        check_scope()
        record_workspace_completion(state, task)
    record = (state.get("_task_workspace_receipts") or {}).get(task_id)
    if (not record or record.get("owner_session_id") != (state.get("session_id") or state.get("id"))
            or record.get("status") not in _STOPPED_STATUSES | {"released"}):
        return {"ok": False, "error": "No stopped workspace owned by this session is recorded."}
    if record["status"] == "released":
        return {"ok": True, **record}
    from tars.agentic.subagents.workspace_execution import unresolved_workspace_calls

    unresolved = unresolved_workspace_calls(state, record["path"])
    if unresolved:
        return {"ok": False, "error_code": "unresolved_workspace_execution",
                "error": "Workspace execution is not confirmed stopped: " + ", ".join(unresolved)}
    for other_id, other in (state.get("_task_workspace_receipts") or {}).items():
        if (other_id != task_id and other.get("status") != "released"
                and PurePath(other["source"]).is_relative_to(PurePath(record["path"]))):
            return {"ok": False, "error_code": "dependent_workspace",
                    "error": "Another owned workspace still depends on this checkout."}
    check_scope()
    if (state.get("_mode", state.get("chat_mode", "execute")) != "execute" or state.get("_review_task")):
        return {"ok": False, "error": "Workspace release requires execute mode."}
    receipt = release_isolated_worktree(
        record["source"], IsolatedWorktree(record["path"], record["branch"]), state,
    )
    if "changes" in receipt:
        return {
            "ok": False, "error_code": "workspace_retained",
            "error": "Workspace still contains changes or artifacts; nothing was removed.",
            "path": record["path"], **receipt,
            "retry_after": "Integrate tracked changes, relocate retained artifacts, "
            "and remove only owned disposable scratch. Do not retry unchanged.",
        }
    record = {**record, "status": "released", **receipt}
    record.pop("retained_reason", None)
    record.pop("release_blocker", None)
    _store_record(state, record)
    return {"ok": True, **record}


def release_result(task_id, state, *, turn_ref=None):
    from tars.agentic.subagents.worktrees import WorktreeAllocationError

    try:
        result = release_task_workspace(task_id, state, turn_ref=turn_ref)
    except WorktreeAllocationError as error:
        result = {"ok": False, "error_code": "workspace_retained", "error": str(error)}
    record = ((state or {}).get("_task_workspace_receipts") or {}).get(task_id)
    if (not result.get("ok") and record and record.get("status") != "released"
            and record.get("owner_session_id") == (state.get("session_id") or state.get("id"))):
        updated = {**record, "retained_reason": result["error"]}
        if "changes" in result:
            updated["release_blocker"] = {
                "changes": result["changes"], "retry_after": result["retry_after"],
            }
        else:
            updated.pop("release_blocker", None)
        if updated != record:
            _store_record(state, updated)
    return json.dumps(result)
