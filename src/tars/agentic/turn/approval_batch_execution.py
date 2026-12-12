"""Execution handoff for approved pending tool batches."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.turn.approval_resume import take_approved_pending_batch
from tars.agentic.turn.turn_tool_approval import approval_batch_matches
from tars.execution_approval import clear_approval
from tars.execution_policy import policy_for_state
from tars.server.confirmation import STALE_TOOL_APPROVAL


class PendingApprovalStaleError(ObjectiveRuntimeError):
    pass


def discard_pending_tool_batch(state: dict[str, Any]) -> None:
    state.pop("_approved_pending_batch", None)
    state.pop("_pending_batch", None)
    state.pop("_pending_messages", None)
    state.pop("_pending_assistant_msg", None)
    state.pop("_objective_model_origin", None)
    state["pending_tool"] = None
    clear_approval(state)


def _retire_stale_batch(state, error):
    discard_pending_tool_batch(state)
    raise PendingApprovalStaleError(
        error.status, "This approval no longer matches the active request. "
        "The pending command was not run.",
    ) from error


def pending_batch_ready(state: dict[str, Any], pending: object) -> bool:
    if not isinstance(pending, dict):
        return False
    if isinstance(state.get("_approved_pending_batch"), list):
        return True
    from tars.agentic.pull_requests.pr_review_profile import is_queued_review_snapshot

    return is_queued_review_snapshot(state, pending)


def execute_pending_tool_batch(
    *,
    state: dict[str, Any],
    pending: dict[str, Any] | None,
    cwd: str,
    on_progress: Any,
    turn_ref: object | None,
    execute_tool_batch: Callable[..., list[dict[str, Any]]],
    turn_was_invalidated: Callable[[dict[str, Any], object | None], bool],
) -> tuple[list[Any], list[dict[str, Any]], bool] | None:
    """Run an approved batch or the server's current-turn PR snapshot."""
    if not pending_batch_ready(state, pending):
        return None
    if turn_was_invalidated(state, turn_ref):
        return None
    from tars.agentic.objective.objective_result_fence import require_approved_model_origin, require_origin

    if isinstance(state.get("_approved_pending_batch"), list):
        if not approval_batch_matches(pending, state["_approved_pending_batch"], cwd):
            discard_pending_tool_batch(state)
            raise PendingApprovalStaleError("revision_conflict", STALE_TOOL_APPROVAL)
        cwd = pending["approval_cwd"]
        from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
        scope = primary_scope_for_state(state)
        if not scope or not scope.get("approval_continuation"):
            try:
                require_approved_model_origin(state)
            except ObjectiveRuntimeError as error:
                if turn_was_invalidated(state, turn_ref):
                    return None
                if error.status in {
                    "revision_conflict", "missing_result_origin", "missing_turn_record",
                }:
                    _retire_stale_batch(state, error)
                raise
    elif state.get("_objective_model_origin") is not None:
        try:
            require_origin(state, state["_objective_model_origin"])
        except ObjectiveRuntimeError as error:
            if turn_was_invalidated(state, turn_ref):
                return None
            if error.status in {
                "revision_conflict", "missing_result_origin", "missing_turn_record",
            }:
                _retire_stale_batch(state, error)
            raise
    if turn_was_invalidated(state, turn_ref):
        return None
    approved_batch = take_approved_pending_batch(state)
    batch = approved_batch if isinstance(approved_batch, list) else state.pop("_pending_batch")
    if not isinstance(batch, list):
        return None

    state.pop("_pending_messages", None)
    state.pop("_pending_assistant_msg", None)
    state["pending_tool"] = None
    if turn_was_invalidated(state, turn_ref):
        clear_approval(state)
        return None
    if policy_for_state(state).configured and approved_batch is None:
        clear_approval(state)

    approved = approved_batch is not None
    try:
        if approved:
            state["_executing_approved_pending_batch"] = True
            state.pop("_objective_model_origin", None)
        tool_results = execute_tool_batch(batch, cwd, on_progress, state, turn_ref)
    finally:
        state.pop("_executing_approved_pending_batch", None)
        clear_approval(state)
    return batch, tool_results, approved
