"""Turn-bound selection of an existing pull request for evidence or correction."""
from __future__ import annotations

import json
import logging
from typing import Any

from tars.agentic.pull_requests.pr_scope_persistence import persist_pr_work_scope
from tars.agentic.pull_requests.pr_snapshot_tool import normalize_pull_request_reference
from tars.turn_steering import current_user_records

_log = logging.getLogger("tars.agentic")

PR_READ_TOOLS = frozenset({
    "GetPullRequestSnapshot", "GetPullRequestFile", "GetPullRequestReviewHistory",
})


def canonical_pr(value: object, state: dict[str, Any]) -> str:
    reference = normalize_pull_request_reference(value)
    if reference.startswith("https://"):
        return reference.casefold()
    repository = str(state.get("repository_id") or "")
    prefix = "repo:github.com/"
    if not repository.startswith(prefix) or len(repository[len(prefix):].split("/")) != 2:
        raise ValueError("A PR number requires a known GitHub repository; supply the full URL.")
    return f"https://github.com/{repository[len(prefix):].casefold()}/pull/{reference}"


def selected_pr_work(state: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(state, dict):
        return None
    selection = state.get("_requested_pr_target")
    if not isinstance(selection, dict):
        return None
    if (selection.get("turn_id") != state.get("_current_turn_id")
            or selection.get("turn_uid") != state.get("_current_turn_uid")
            or selection.get("user_text")
            != (state.get("_current_user_text") or state.get("user_text"))
            or selection.get("source_user_index", 0) < len(current_user_records(state)) - 1):
        return None
    return selection


def _record_selection(
    state: dict[str, Any], selection: dict[str, Any], *,
    kind: str, source_index: int, quote: str, read_only_prs: list[str] | None,
    remaining_prs: list[str] | None, call_id: str, clear_ended: bool = False,
) -> str:
    selection = dict(selection)
    if read_only_prs is not None or selection.get("source_user_index") != source_index:
        selection["read_only_prs"] = read_only_prs or []
    if remaining_prs is not None or selection.get("source_user_index") != source_index:
        selection["remaining_prs"] = remaining_prs or []
    if selection.get("source_user_index") != source_index or not selection.get("source_call_id"):
        selection["source_call_id"] = call_id
    selection["source_user_index"] = source_index
    selection["user_request_quote"] = quote
    pending_push = (state.get("_pending_pr_review_pushes") or {}).get(selection["reference"])
    if pending_push is not None and selection["kind"] == "fix":
        selection.update(review_active=True, review_cycle=True, rereview_head=pending_push["head"])
        clear_ended = True
    changes = {"_requested_pr_target": selection}
    if clear_ended:
        changes.update(_review_scope_ended_turn_id=None, _review_scope_ended_source_index=None)
    persist_pr_work_scope(state, **changes)
    restore_pr_work_scope(state)
    return json.dumps({
        "pr": selection["reference"],
        "kind": kind,
        "phase": "review" if selection["review_active"] else kind,
        **({"required_review_head": selection["rereview_head"]} if selection.get("rereview_head") else {}),
        "read_only_prs": selection.get("read_only_prs", []),
        "remaining_prs": selection.get("remaining_prs", []),
        "selected": True,
    })


def select_pr_work(
    args: dict[str, Any], state: dict[str, Any] | None, call_id: str = "",
) -> str:
    if not isinstance(state, dict):
        return "BLOCKED: PR selection requires an active user turn."
    kind, quote = args.get("kind"), args.get("user_request_quote")
    records = current_user_records(state)
    sources = [
        index for index, record in enumerate(records)
        if isinstance(quote, str) and quote.strip()
        and quote in str(record.get("content") or "")
    ]
    if kind not in ("snapshot", "review", "fix") or not sources or sources[-1] != len(records) - 1:
        return "BLOCKED: Select the PR from an exact quote in the current user request."
    source_index = sources[-1]
    user_text = str(state.get("_current_user_text") or state.get("user_text") or "")
    read_only_prs = args.get("read_only_prs")
    remaining_prs = args.get("remaining_prs")
    if "read_only_prs" in args and not isinstance(read_only_prs, list):
        return "BLOCKED: read_only_prs must be a list of PR references."
    if "remaining_prs" in args and not isinstance(remaining_prs, list):
        return "BLOCKED: remaining_prs must be a list of PR references."
    if kind == "snapshot" and (read_only_prs or remaining_prs):
        return "BLOCKED: A snapshot selection only pins the selected PR."
    try:
        requested = canonical_pr(args.get("pr"), state)
        if read_only_prs is not None:
            read_only_prs = sorted({
                canonical_pr(reference, state) for reference in read_only_prs
            } - {requested})
        if remaining_prs is not None:
            remaining_prs = sorted({
                canonical_pr(reference, state) for reference in remaining_prs
            } - {requested})
    except ValueError as error:
        return f"BLOCKED: {error}"
    # The model resolves conversational references; the quote binds that selection
    # to the latest user message without parsing the user's intent a second time.
    previous = state.get("_requested_pr_target")
    if not isinstance(previous, dict) or (
        previous.get("turn_id") != state.get("_current_turn_id")
        or previous.get("turn_uid") != state.get("_current_turn_uid")
    ):
        previous = None
    same_source = previous is not None and source_index == previous.get("source_user_index")
    replacing = False
    if (same_source and previous.get("reference") == requested
            and remaining_prs is not None
            and remaining_prs != previous.get("remaining_prs", [])):
        return "BLOCKED: This request's remaining PR targets were already selected."
    if previous is not None and (
        previous.get("reference") != requested
        or (previous.get("kind") == "review" and kind == "fix")
        or (previous.get("kind") == "snapshot" and kind != "snapshot")
    ):
        if source_index <= previous.get("source_user_index", 0):
            if previous.get("rereview_head"):
                return "BLOCKED: Finish re-reviewing the pushed fix before switching PR targets."
            delivered_prior_fix = (
                source_index == previous.get("source_user_index", 0)
                and previous.get("reference") != requested
                and previous.get("kind") == "fix"
                and _delivered_fix_in_this_turn(
                    state, previous["reference"], previous.get("source_call_id", ""),
                )
            )
            if not delivered_prior_fix:
                if (previous.get("kind") == "fix"
                        and previous.get("reference") != requested):
                    return "BLOCKED: Deliver the selected PR before switching to another in this request."
                return "BLOCKED: A newer user message is required to change this PR or action."
            if requested not in previous.get("remaining_prs", []):
                return "BLOCKED: This PR was not selected as a remaining target in this request."
            remaining_prs = [
                reference for reference in previous["remaining_prs"] if reference != requested
            ]
        from tars.agentic.pull_requests.pr_review_profile import (
            _clear_stale_snapshot_request,
            end_review_scope,
        )

        if previous.get("review_active"):
            end_review_scope(state)
        _clear_stale_snapshot_request(state, requested)
        replacing = True
        previous = None
    if kind in {"snapshot", "review"}:
        from tars.remote_execution_capabilities import remote_tool_unavailable

        unavailable = remote_tool_unavailable(state, "GetPullRequestSnapshot")
        if unavailable:
            return unavailable
    if previous is not None:
        if previous.get("kind") == "fix" and kind == "review":
            return _record_selection(
                state, {**previous, "review_active": True, "review_cycle": True},
                kind=kind, source_index=source_index, quote=quote, read_only_prs=read_only_prs,
                remaining_prs=remaining_prs, call_id=call_id, clear_ended=True,
            )
        if (previous.get("kind") != kind
                or (kind == "review"
                    and state.get("_review_scope_ended_turn_id") == state.get("_current_turn_id"))):
            return "BLOCKED: This turn already selected a different PR or action."
        return _record_selection(
            state, previous, kind=kind, source_index=source_index, quote=quote,
            read_only_prs=read_only_prs, remaining_prs=remaining_prs, call_id=call_id,
        )
    if not replacing and state.get("_review_scope_ended_turn_id") == state.get("_current_turn_id"):
        if source_index <= state.get("_review_scope_ended_source_index", 0):
            return "BLOCKED: This turn's PR review scope has ended."
    selection = {
        "turn_id": state.get("_current_turn_id"),
        "turn_uid": state.get("_current_turn_uid"),
        "user_text": user_text,
        "reference": requested,
        "kind": kind,
        "review_active": kind == "review",
    }
    return _record_selection(
        state, selection, kind=kind, source_index=source_index, quote=quote,
        read_only_prs=read_only_prs, remaining_prs=remaining_prs, call_id=call_id, clear_ended=True,
    )


def restore_pr_work_scope(state: dict[str, Any]) -> None:
    selection = selected_pr_work(state)
    ended_turn = state.get("_review_scope_ended_turn_id")
    if (ended_turn is not None and ended_turn == state.get("_current_turn_id")
            and state.get("_review_scope_ended_source_index", -1) >= len(current_user_records(state)) - 1
            and not (selection or {}).get("review_active")):
        state["_review_task"] = False
    if selection is None:
        return
    if not selection.get("review_active"):
        from tars.agentic.pull_requests.pr_review_profile import resume_review_after_fix

        resume_review_after_fix(state)
        return
    from tars.agentic.pull_requests.pr_review_profile import initialize_pr_review_execution

    state["_review_task"] = True
    initialize_pr_review_execution(
        state, reference=selection["reference"],
        user_text=selection["user_text"], enqueue_snapshot=False,
    )


def _created_in_this_turn(state: dict[str, Any], requested: str) -> bool:
    turn_id = state.get("_current_turn_id")
    by_turn = state.get("_tool_evidence_by_turn") or {}
    entries = by_turn.get(str(turn_id)) or []
    for entry in entries:
        if (entry.get("name") != "NewPrDelivery"
                or entry.get("turn_id") != turn_id
                or entry.get("execution_status") in {"not_executed", "unknown"}
                or entry.get("inherited") or entry.get("objective_stale")
                or entry.get("is_error")):
            continue
        output = entry.get("output")
        if not isinstance(output, str):
            continue
        try:
            result = json.loads(output)
            if (isinstance(result, dict) and result.get("status") == "succeeded"
                    and canonical_pr(result.get("pr_url"), state) == requested):
                return True
        except ValueError as error:
            _log.debug("NewPrDelivery receipt did not establish PR scope: %s", error)
    return False


def _delivered_fix_in_this_turn(
    state: dict[str, Any], requested: str, source_call_id: str,
) -> bool:
    if not source_call_id:
        return False
    by_turn = state.get("_tool_evidence_by_turn") or {}
    entries = by_turn.get(str(state.get("_current_turn_id"))) or []
    selection_seen = False
    for entry in entries:
        if entry.get("call_id") == source_call_id:
            selection_seen = (
                entry.get("name") == "SelectPrWork"
                and entry.get("turn_id") == state.get("_current_turn_id")
                and not entry.get("inherited")
            )
            continue
        if not selection_seen:
            continue
        if (entry.get("name") != "PrReviewFixDelivery"
                or entry.get("turn_id") != state.get("_current_turn_id")
                or entry.get("execution_status") in {"not_executed", "unknown"}
                or entry.get("inherited") or entry.get("objective_stale")
                or entry.get("is_error")):
            continue
        try:
            result = json.loads(entry.get("output") or "")
        except json.JSONDecodeError:
            continue
        if not isinstance(result, dict):
            continue
        if result.get("status") != "succeeded":
            continue
        try:
            delivered = canonical_pr(result.get("pr_url"), state)
        except ValueError:
            continue
        if delivered == requested:
            return True
    return False


def pr_work_block(state: dict[str, Any] | None, name: str, args: dict[str, Any]) -> str:
    if name not in PR_READ_TOOLS:
        return ""
    if not isinstance(state, dict):
        return "BLOCKED: PR review reads require an active user turn."
    try:
        requested = canonical_pr(args.get("pr"), state)
    except ValueError as error:
        return f"BLOCKED: {error}"
    selection = selected_pr_work(state)
    snapshot_only = selection is not None and selection.get("kind") == "snapshot"
    if selection is not None and (
        (selection.get("reference") == requested
         and (not snapshot_only or name == "GetPullRequestSnapshot"))
        or (not snapshot_only and requested in selection.get("read_only_prs", []))
    ):
        return ""
    if isinstance(state.get("_requested_pr_target"), dict) and selection is None:
        return "BLOCKED: A newer user request requires a fresh PR selection."
    profile = state.get("_pr_review_execution")
    if (not snapshot_only and state.get("_review_task") and isinstance(profile, dict)
            and profile.get("turn_id") == state.get("_current_turn_id")
            and canonical_pr(profile.get("pr_reference"), state) == requested):
        return ""
    if name == "GetPullRequestSnapshot":
        pending = state.get("_pending_pr_usage_checkpoint") or {}
        if isinstance(pending, dict) and pending.get("pr_url"):
            try:
                if canonical_pr(pending["pr_url"], state) == requested:
                    return ""
            except ValueError as error:
                return f"BLOCKED: {error}"
        if _created_in_this_turn(state, requested):
            return ""
    if snapshot_only:
        return "BLOCKED: A snapshot selection only permits the selected PR snapshot."
    return "BLOCKED: Select this PR from the current user request before reading its evidence."
