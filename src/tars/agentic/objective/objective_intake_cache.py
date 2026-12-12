"""Publish verified semantic intake without keeping stale classifier decisions."""
from __future__ import annotations


def publish_objective_focus(state, tree):
    """Legacy prompt fields are views, never a second scope authority."""
    from tars.agentic.objective.objective_compatibility import publish_compatibility_view

    publish_compatibility_view(state, tree)
    from tars.agentic.primary.primary_turn_scope import publish_primary_scope

    publish_primary_scope(state, tree)
    turn_uid = state.get("_current_turn_uid")
    successor = next((receipt for receipt in reversed(tree.history)
                      if receipt.operation.source.turn_id == turn_uid
                      and receipt.operation.intake_transition is not None
                      and receipt.operation.intake_transition.get("tool_root_admission") is True),
                     None)
    if successor is None:
        state.pop("_objective_successor_committed_turn_uid", None)
    else:
        state["_objective_successor_committed_turn_uid"] = turn_uid


def settled_intake_after_race(runtime, original_tree, item):
    """Use a durable winner rather than recommitting a stale classifier result."""
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

    latest = runtime.resume()
    if latest.revision == original_tree.revision:
        return None
    resolved = latest.interpretations.get(item.id)
    if resolved is None or resolved.status == item.status:
        raise ObjectiveRuntimeError(
            "revision_conflict", "objective changed during interpretation",
        )
    return latest


def commit_or_adopt_intake(runtime, original_tree, item, operation, context):
    """Only the acknowledged winner may publish an interpretation."""
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

    settled = settled_intake_after_race(runtime, original_tree, item)
    if settled is not None:
        return settled, False
    try:
        return runtime.commit(operation, context), True
    except ObjectiveRuntimeError as exc:
        if (
            exc.status != "invalid_operation"
            or str(exc) != "operation ID reused with different content"
        ):
            raise
        settled = settled_intake_after_race(runtime, original_tree, item)
        if settled is None:
            raise
        return settled, False
