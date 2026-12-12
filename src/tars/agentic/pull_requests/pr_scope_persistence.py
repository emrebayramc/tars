"""Persist a proposed PR scope before it becomes live authority."""
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

PR_SCOPE_RECOVERY_KEYS = (
    "_requested_pr_target",
    "_pr_review_execution",
    "_review_scope_ended_turn_id",
    "_review_scope_ended_source_index",
    "_pending_pr_review_pushes",
    "_unapplied_pr_review_pushes",
)


def persist_pr_work_scope(state, **changes):
    journal = state.get("_session_journal")
    if callable(journal):
        try:
            recorded = journal({
                "kind": "pr_work_scope",
                "turn_id": state.get("_current_turn_id"),
                "changes": changes,
            })
        except Exception as error:
            raise ObjectiveRuntimeError("persistence_failure", "PR scope journal write failed") from error
        if recorded is not True:
            raise ObjectiveRuntimeError("persistence_failure", "PR scope was not durably recorded")
    else:
        apply_pr_scope_changes(state, changes)


def _phase(selection):
    record = selection if isinstance(selection, dict) else {}
    return tuple(record.get(key) for key in (
        "turn_uid", "reference", "kind", "review_active", "rereview_head",
    ))


def pr_scope_event_changes(event):
    if event.get("kind") == "pr_work_scope":
        return event["changes"]
    if event.get("kind") == "remote_dispatch":
        return event.get("pr_scope_changes")
    return None


def apply_pr_scope_changes(state, changes):
    if ("_requested_pr_target" in changes
            and (_phase(state.get("_requested_pr_target")) != _phase(changes["_requested_pr_target"])
                 or changes.get("_review_scope_ended_turn_id") is not None)):
        state.pop("_pr_review_execution", None)
    for key in PR_SCOPE_RECOVERY_KEYS:
        if key in changes:
            if changes[key] is None:
                state.pop(key, None)
            else:
                state[key] = changes[key]
