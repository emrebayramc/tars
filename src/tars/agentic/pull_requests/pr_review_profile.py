"""Target-scoped state management for bounded pull-request reviews."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any
from uuid import uuid4

from tars.agentic.pull_requests.pr_review_cache import cache_review, prior_review, snapshot_arguments
from tars.agentic.pull_requests.pr_snapshot_tool import normalize_pull_request_reference

_PROFILE_KEY = "_pr_review_execution"


def pull_request_target(value: object) -> str:
    """Return the target key shared by numeric and full-URL PR references."""
    return normalize_pull_request_reference(value).rsplit("/", 1)[-1]


def _clear_stale_snapshot_request(state: dict[str, Any], reference: str) -> None:
    from tars.agentic.pull_requests.pr_work_scope import canonical_pr

    pending = state.get("pending_tool")
    if not isinstance(pending, dict) or pending.get("name") != "GetPullRequestSnapshot":
        return
    args = pending.get("args")
    pending_reference = args.get("pr") if isinstance(args, dict) else None
    try:
        stale = canonical_pr(pending_reference, state) != canonical_pr(reference, state)
    except ValueError:
        stale = True
    if stale:
        state.pop("pending_tool", None)
        state.pop("_pending_batch", None)


def _profile(state: dict[str, Any]) -> dict[str, Any] | None:
    profile = state.get(_PROFILE_KEY)
    return profile if isinstance(profile, dict) else None


def _snapshot_matches_fix(state, selection):
    from tars.agentic.pull_requests.pr_review_push import pending_review_push

    profile = _profile(state) or {}
    snapshot = profile.get("snapshot")
    if not isinstance(snapshot, dict):
        return False
    live_call_id = (
        snapshot.get("verified_by_call_id") if profile.get("snapshot_reused")
        else snapshot.get("call_id")
    )
    pending = pending_review_push(state, selection.get("reference"))
    reviewed_head = pending.get("snapshot_head") if pending else selection["rereview_head"]
    return (
        profile.get("turn_id") == state.get("_current_turn_id")
        and profile.get("pr_reference") == selection.get("reference")
        and reviewed_head is not None and snapshot.get("head_ref_oid") == reviewed_head
        and (pending is None or (
            pending["head"] == selection["rereview_head"]
            and live_call_id is not None and pending.get("snapshot_call_id") == live_call_id
        ))
    )


def _require_fix_snapshot(state, selection):
    if not _snapshot_matches_fix(state, selection):
        from tars.agentic.objective.objective_work_view import ObjectiveContractError

        raise ObjectiveContractError(
            "invalid_acceptance",
            "review requires a live snapshot proving the current head includes the pushed fix",
            issue="missing_review_snapshot", expected_head=selection["rereview_head"],
        )


def _completed_read_only_review_changes(state):
    if state.get("_objective_delegation") is not None:
        return {}
    from tars.agentic.pull_requests.pr_review_push import pending_review_push, review_push_changes
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work

    selection = selected_pr_work(state)
    if selection is None or selection.get("kind") != "review" or not selection.get("review_active"):
        return {}
    reference = selection["reference"]
    pending = pending_review_push(state, reference)
    if pending is not None and _snapshot_matches_fix(state, {**selection, "rereview_head": pending["head"]}):
        return review_push_changes(state, reference, None)
    return {}


def record_completed_pr_review(state):
    """A later read-only review can settle the push without leaving review mode."""
    from tars.agentic.pull_requests.pr_scope_persistence import persist_pr_work_scope

    if changes := _completed_read_only_review_changes(state):
        persist_pr_work_scope(state, **changes)


def require_review_snapshot_for_completion(state: dict[str, Any], decision: Any) -> None:
    from tars.agentic.objective.objective_work_view import ObjectiveContractError
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work
    from tars.turn_steering import current_user_records

    selection = selected_pr_work(state)
    assessment = decision.delivery_assessment
    delivered = assessment is not None and assessment.status == "delivered"
    completed = delivered or (
        decision.status == "completed" and decision.execution_scope != "answer"
    )
    if selection is not None and selection.get("rereview_head") and (
        completed or decision.review_scope_action == "end" or decision.next_action_kind == "execute"
    ):
        _require_fix_snapshot(state, selection)
    if not state.get("_review_task") or not completed:
        return
    profile = _profile(state)
    if (profile is not None and profile.get("turn_id") == state.get("_current_turn_id")
            and isinstance(profile.get("snapshot"), dict)):
        if selection is not None:
            if (selection.get("review_active")
                    and profile.get("pr_reference") == selection.get("reference")):
                return
        elif len(current_user_records(state)) == 1:
            previous = state.get("_requested_pr_target")
            if (not isinstance(previous, dict)
                    or previous.get("turn_uid") != state.get("_current_turn_uid")):
                return
    raise ObjectiveContractError(
        "invalid_acceptance", "a completed PR review requires a current-target live snapshot",
        issue="missing_review_snapshot",
    )


def new_evidence_profile(turn_id, reference, *, snapshot_call_id="", prior=None):
    return {
        "turn_id": turn_id,
        "pr_reference": reference,
        "pr_target": pull_request_target(reference),
        "snapshot": None,
        "snapshot_call_id": snapshot_call_id,
        "snapshot_pending": {"call_id": snapshot_call_id} if snapshot_call_id else None,
        "candidate_ledger": [],
        "candidate_discovery_call_ids": [],
        "prior_review": prior,
    }


def _snapshot_call_id(profile: dict[str, Any]) -> str:
    call_id = profile.get("snapshot_call_id")
    if not isinstance(call_id, str) or not call_id:
        call_id = f"pr-review-snapshot-{uuid4().hex}"
        profile["snapshot_call_id"] = call_id
    return call_id


def _snapshot_source(fn_name: str, fn_args: dict[str, Any]) -> str:
    """Identify the sole dedicated live PR evidence tool."""
    if fn_name != "GetPullRequestSnapshot":
        return ""
    try:
        normalize_pull_request_reference(fn_args.get("pr"))
    except ValueError:
        return ""
    return "github_pr_live_head_files"


def _enqueue_live_snapshot(state: dict[str, Any], reference: str) -> None:
    """Make live head-plus-files retrieval an executor action, not a model choice."""
    profile = _profile(state)
    if profile is None or state.get("pending_tool"):
        return
    from tars.remote_execution_capabilities import remote_tool_unavailable

    if remote_tool_unavailable(state, "GetPullRequestSnapshot"):
        return
    call_id = _snapshot_call_id(profile)
    batch = [(call_id, "GetPullRequestSnapshot", snapshot_arguments(profile))]
    state["pending_tool"] = {
        "id": call_id,
        "name": "GetPullRequestSnapshot",
        "args": batch[0][2],
    }
    state["_pending_batch"] = batch
    profile["snapshot_pending"] = {"call_id": call_id}


def is_queued_review_snapshot(state: dict[str, Any], pending: dict[str, Any]) -> bool:
    profile = _profile(state)
    batch = state.get("_pending_batch")
    if (not state.get("_review_task") or not profile
            or profile.get("turn_id") != state.get("_current_turn_id")
            or not isinstance(batch, list) or len(batch) != 1):
        return False
    call_id = profile.get("snapshot_call_id")
    if not call_id or profile.get("snapshot_pending") != {"call_id": call_id}:
        return False
    args = snapshot_arguments(profile)
    return (
        pending == {"id": call_id, "name": "GetPullRequestSnapshot", "args": args}
        and isinstance(batch[0], (tuple, list))
        and tuple(batch[0]) == (call_id, "GetPullRequestSnapshot", args)
    )


def end_review_scope(
    state: dict[str, Any], *, review_finished: bool = False, completed_read_only: bool = False,
) -> None:
    """Release only review controls, retaining the mode, focus, and pinned evidence."""
    if state.get("_objective_delegation") is not None:
        from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

        raise ObjectiveRuntimeError("restricted_tool", "a delegated worker cannot end review scope")
    from tars.agentic.pull_requests.pr_review_push import pending_review_push, review_push_changes
    from tars.agentic.pull_requests.pr_scope_persistence import persist_pr_work_scope
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work

    current = state.get("_requested_pr_target")
    selection = dict(current) if isinstance(current, dict) else None
    changes = _completed_read_only_review_changes(state) if completed_read_only else {}
    if review_finished and selection is not None and selection.get("rereview_head"):
        if selected_pr_work(state) is not current:
            from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

            raise ObjectiveRuntimeError("invalid_acceptance", "the review selection is no longer current")
        _require_fix_snapshot(state, selection)
        head = selection.pop("rereview_head")
        pending = pending_review_push(state, selection["reference"])
        if pending is not None and pending["head"] == head:
            changes = review_push_changes(state, selection["reference"], None)
    source_index = selection.get("source_user_index", 0) if selection is not None else 0
    if selection is not None:
        if selection.get("kind") == "review":
            selection = None
        else:
            selection["review_active"] = False
    profile = _profile(state)
    persist_pr_work_scope(
        state, _requested_pr_target=selection,
        _review_scope_ended_turn_id=state.get("_current_turn_id"),
        _review_scope_ended_source_index=source_index, **changes,
    )
    if profile is not None:
        cache_review(state, profile)
    state.pop(_PROFILE_KEY, None)
    state["_review_task"] = False


def begin_fix_review(state, selection):
    if selection.get("review_active"):
        return
    from tars.agentic.pull_requests.pr_scope_persistence import persist_pr_work_scope

    persist_pr_work_scope(
        state, _requested_pr_target={**selection, "review_active": True, "review_cycle": True},
        _review_scope_ended_turn_id=None, _review_scope_ended_source_index=None,
    )
    state["_review_task"] = True
    initialize_pr_review_execution(
        state, user_text=selection["user_text"], reference=selection["reference"],
        enqueue_snapshot=False,
    )


def _executable_fix_selection(state):
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work

    selection = selected_pr_work(state)
    if (selection is not None and selection.get("kind") == "fix"
            and state.get("_objective_delegation") is None
            and state.get("_mode", state.get("chat_mode", "execute")) == "execute"):
        return selection
    return None


def resume_review_after_fix(state):
    selection = _executable_fix_selection(state)
    if selection is not None and selection.get("rereview_head"):
        begin_fix_review(state, selection)


def fix_review_handoff(state, decision):
    """Return the next phase of an already-authorized review-and-fix turn."""
    if (decision.execution_scope == "answer"
            or decision.status == "needs_input"
            or decision.next_action_kind in {"input", "approval"}):
        return ""
    selection = _executable_fix_selection(state)
    can_continue = decision.status == "completed" or (
        decision.next_action_kind == "execute" and decision.next_action_scope == "continuation"
    )
    if selection is not None and selection.get("review_active") and (
        not selection.get("rereview_head") or (
            can_continue and _snapshot_matches_fix(state, selection)
        )
    ):
        from tars.agentic.objective.objective_work_view import ObjectiveContractError
        from tars.agentic.primary.primary_terminal_contract import validate_terminal_proposal

        try:
            validate_terminal_proposal(decision, state)
            if decision.status == "completed":
                require_review_snapshot_for_completion(state, decision)
        except ObjectiveContractError:
            # Normal admission owns the repair. Do not advance the phase first.
            return ""
        end_review_scope(state, review_finished=True)
        return (
            "The read-only review phase ended; the original PR fix scope is still active. "
            "Continue with authorized fixes or delivery. A review finding is not itself "
            "an execution blocker. Report a blocker only if it still applies in this phase."
        )
    return ""


def terminal_review_snapshot_batch(
    state: dict[str, Any], content: str = "",
) -> list[tuple[str, str, dict]] | None:
    try:
        payload = json.loads(content) if content else None
    except json.JSONDecodeError:
        payload = None
    profile = _profile(state)
    if (not state.get("_review_task") or profile is None
            or isinstance(profile.get("snapshot"), dict)
            or isinstance(profile.get("snapshot_failed"), dict)
            or isinstance(profile.get("snapshot_pending"), dict)):
        return None
    if isinstance(payload, dict) and payload.get("review_scope_action") == "end":
        from tars.agentic.pull_requests.pr_work_scope import selected_pr_work

        if not (selected_pr_work(state) or {}).get("rereview_head"):
            return None
    from tars.remote_execution_capabilities import remote_tool_unavailable

    if remote_tool_unavailable(state, "GetPullRequestSnapshot"):
        return None
    call_id = _snapshot_call_id(profile)
    profile["snapshot_pending"] = {"call_id": call_id}
    return [(call_id, "GetPullRequestSnapshot", snapshot_arguments(profile))]


def initialize_pr_review_execution(
    state: dict[str, Any], user_text: str = "", *, snapshot_call_id: str = "",
    enqueue_snapshot: bool = True, reference: str = "",
) -> None:
    """Start one bounded profile, replacing evidence when the PR target changes."""
    if not state.get("_review_task"):
        state.pop(_PROFILE_KEY, None)
        return
    if not reference:
        existing = _profile(state)
        if existing is None or existing.get("turn_id") != state.get("_current_turn_id"):
            state.pop(_PROFILE_KEY, None)
        return
    reference = normalize_pull_request_reference(reference)
    turn_id = state.get("_current_turn_id")
    from tars.agentic.pull_requests.pr_review_push import pending_review_push

    pending = pending_review_push(state, reference.casefold()) or {}
    review_push_head = pending.get("head")
    existing = _profile(state)
    if (
        existing is not None
        and existing.get("turn_id") == turn_id
        and existing.get("pr_reference") == reference
        and existing.get("review_push_head") == review_push_head
    ):
        return
    _clear_stale_snapshot_request(state, reference)
    state[_PROFILE_KEY] = new_evidence_profile(
        turn_id, reference, snapshot_call_id=snapshot_call_id,
        prior=prior_review(state, reference),
    )
    if review_push_head:
        state[_PROFILE_KEY]["review_push_head"] = review_push_head
    if enqueue_snapshot and not snapshot_call_id:
        _enqueue_live_snapshot(state, reference)


def restore_recovered_pr_snapshot(state, batch):
    """Recover the pending review binding from an accepted, journaled outbox call."""
    from tars.agentic.pull_requests.pr_review_push import pending_review_push
    from tars.agentic.pull_requests.pr_work_scope import canonical_pr, selected_pr_work

    selection = selected_pr_work(state)
    if selection is None or not selection.get("review_active"):
        return
    reference = selection["reference"]
    pending_push = pending_review_push(state, reference)
    matches = []
    for call_id, name, args in batch:
        if name != "GetPullRequestSnapshot":
            continue
        try:
            target = canonical_pr(args.get("pr"), state)
        except ValueError:
            continue
        if target == reference and (pending_push is None or (
            args.get("known_head_ref_oid") == pending_push["head"]
            and args.get("known_base_ref_oid") is None
        )):
            matches.append(call_id)
    if len(matches) != 1:
        return
    call_id = matches[0]
    state["_review_task"] = True
    initialize_pr_review_execution(
        state, user_text=selection["user_text"], reference=reference,
        snapshot_call_id=call_id, enqueue_snapshot=False,
    )
    profile = _profile(state)
    if profile is not None and profile.get("snapshot") is None:
        pending_snapshot = profile.get("snapshot_pending")
        if pending_snapshot is None or pending_snapshot.get("call_id") == call_id:
            profile["snapshot_pending"] = {"call_id": call_id}
            profile["snapshot_call_id"] = call_id


def release_stale_review_snapshots(state, call_ids):
    """Drop only bindings for stale receipts, without accepting their content."""
    profile = _profile(state)
    if profile is None or profile.get("turn_id") != state.get("_current_turn_id"):
        return

    def matching_profiles(main):
        for candidate in (main, *(main.get("supporting_prs") or {}).values()):
            pending = candidate.get("snapshot_pending") or {}
            if pending.get("call_id") in call_ids:
                yield candidate, pending["call_id"]

    if next(matching_profiles(profile), None) is None:
        return
    from tars.agentic.pull_requests.pr_scope_persistence import persist_pr_work_scope

    updated = deepcopy(profile)
    for candidate, call_id in matching_profiles(updated):
        candidate["snapshot_pending"] = None
        if candidate.get("snapshot_call_id") == call_id:
            candidate["snapshot_call_id"] = ""
    persist_pr_work_scope(state, _pr_review_execution=updated)
