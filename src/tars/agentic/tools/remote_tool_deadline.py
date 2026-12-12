"""Settle a remote wait against the same authority used to commit callbacks."""
from tars.agentic.objective.objective_result_fence import receipt_owner
from tars.server.remote_tool_inbox import (
    drain_inbox_results,
    record_remote_tool_timeout,
    require_remote_tool_dispatch,
)
from tars.server.remote_tool_inbox_state import (
    close_missing_review_snapshots,
    retire_unleased_review_pushes,
)
from tars.server.session_store import session_persistence_authority


def resolve_remote_tool_deadline(
    state, broker, expected_order, turn_ref, *, deadline_s,
    timeout_source="server_remote_tool_results_deadline",
    classification="no_completion_callback", unclaimed_only=False,
):
    from tars.agentic.tools.remote_tool_bridge import (
        RemoteToolResultsDeadlineExceededError,
        TurnSupersededError,
        _execution_receipt_call_ids,
        _take_ready_remote_results,
        _turn_was_invalidated,
    )

    owner = receipt_owner(state)
    with session_persistence_authority(owner) as allowed:
        if not allowed or _turn_was_invalidated(state, turn_ref):
            raise TurnSupersededError()
        require_remote_tool_dispatch(state)
        ready = _take_ready_remote_results(broker, state, expected_order)
        if ready is not None:
            return ready
        available = broker.available_call_ids() & set(expected_order)
        missing = set(expected_order) - available
        if unclaimed_only:
            if not missing or _execution_receipt_call_ids(owner, missing):
                return None
        missing_order = [call_id for call_id in expected_order if call_id in missing]
        record_remote_tool_timeout(
            state, turn_id=state.get("_current_turn_id"),
            expected_call_ids=missing_order, batch_call_ids=expected_order,
            deadline_s=deadline_s, timeout_source=timeout_source,
            timeout_classification=classification,
        )
        if not unclaimed_only:
            retire_unleased_review_pushes(
                owner, missing, expected_turn=(state.get("_current_turn_uid"), turn_ref),
            )
            # Receipt-deadline recovery may still wait for a reconnect; only a
            # completion deadline settles missing snapshots with a timeout result.
            close_missing_review_snapshots(owner, missing)
        partial = []
        if available:
            partial = broker.wait_for(sorted(available), timeout=0) or []
            # Receipt-deadline handlers checkpoint partial results before retirement.
            if not unclaimed_only:
                drain_inbox_results(state, sorted(available))
        raise RemoteToolResultsDeadlineExceededError(
            f"Remote tool wait ended after {deadline_s:.0f}s ({classification}). "
            f"Missing tool_call_id(s): {missing_order}. Received: {sorted(available)}.",
            deadline_s=deadline_s, missing_call_ids=missing_order,
            partial_results=partial, timeout_source=timeout_source,
            classification=classification,
        )
