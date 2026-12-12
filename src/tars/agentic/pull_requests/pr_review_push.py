"""Recover a review-and-fix push without replaying the side effect."""
import json
from contextlib import contextmanager
from contextvars import ContextVar

from tars.agentic.pull_requests.pr_scope_persistence import persist_pr_work_scope
from tars.agentic.workspace.checkout_executor import parse_checkout_receipt

_PENDING = "_pending_pr_review_pushes"
_UNAPPLIED = "_unapplied_pr_review_pushes"
_prepared_push = ContextVar("prepared_review_push", default=None)


def pending_review_push(state, reference):
    return ((state or {}).get(_PENDING) or {}).get(reference)


def unapplied_review_push(state, reference):
    return ((state or {}).get(_UNAPPLIED) or {}).get(reference)


def _unapplied_changes(state, reference, record):
    pushes = dict(state.get(_UNAPPLIED) or {})
    if record is None:
        pushes.pop(reference, None)
    else:
        pushes[reference] = record
    return {_UNAPPLIED: pushes or None}


def review_push_changes(state, reference, pending):
    pushes = dict(state.get(_PENDING) or {})
    if pending is None:
        pushes.pop(reference, None)
    else:
        pushes[reference] = pending
    return {_PENDING: pushes or None}


@contextmanager
def stage_review_push(
    state, selection, *, head, prior_head, target, call_id, checkout_call_id, arguments_digest,
    repository_path,
):
    """Keep the intent private until the exact command reaches dispatch."""
    if checkout_call_id is None:
        yield None
        return
    pending = {
        "head": head,
        "prior_head": prior_head,
        "head_repository": target["headRepository"],
        "head_ref": target["headRefName"],
        "repository_path": repository_path,
        "call_id": call_id,
        "checkout_call_id": checkout_call_id,
        "checkout_arguments_digest": arguments_digest,
        "turn_uid": state.get("_current_turn_uid"),
        "acknowledged": False,
    }
    token = _prepared_push.set((state, state.get("_turn_token"), selection, pending))
    try:
        yield pending
    finally:
        _prepared_push.reset(token)


def review_push_dispatch_changes(state, call_id, args):
    staged = _prepared_push.get()
    if staged is None:
        return {}
    owner, turn_token, selection, pending = staged
    if pending["checkout_call_id"] != call_id:
        return {}
    from tars.agentic.objective.objective_result_fence import argument_digest
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work

    if (owner is not state or state.get("_turn_token") != turn_token
            or selected_pr_work(state) is not selection
            or argument_digest(args) != pending["checkout_arguments_digest"]):
        raise ObjectiveRuntimeError(
            "invalid_operation", "PR push dispatch no longer matches its selected intent",
        )
    return {
        "_requested_pr_target": {**selection, "rereview_head": pending["head"]},
        **review_push_changes(state, selection["reference"], pending),
        **_unapplied_changes(state, selection["reference"], None),
    }


def acknowledge_review_push(state, reference, pending):
    if pending_review_push(state, reference) != pending:
        return
    persist_pr_work_scope(
        state, **review_push_changes(state, reference, {**pending, "acknowledged": True}),
    )


def review_push_was_rejected(pending, result):
    if not result or result["returncode"] <= 0:
        return False
    ref = "refs/heads/" + pending["head_ref"]
    # Git push --porcelain emits a tab-delimited record per destination ref.
    statuses = [
        (flag, summary) for line in result["stdout"].splitlines()
        if len(fields := line.split("\t", 2)) == 3
        for flag, refs, summary in [fields] if refs.partition(":")[2] == ref
    ]
    if len(statuses) != 1:
        return False
    flag, summary = statuses[0]
    return flag == "!" and summary.partition(" (")[0] in {"[rejected]", "[remote rejected]"}


def record_unapplied_review_push(state, reference, pending):
    if pending_review_push(state, reference) != pending:
        return
    changes = {
        **review_push_changes(state, reference, None),
        **_unapplied_changes(state, reference, pending),
    }
    current = state.get("_requested_pr_target") or {}
    if current.get("reference") == reference and current.get("rereview_head") == pending["head"]:
        selection = dict(current)
        selection.pop("rereview_head")
        changes["_requested_pr_target"] = selection
    persist_pr_work_scope(state, **changes)


def reconcile_review_push_checkout(state, call_id, args, output):
    """Apply a checkout result only to the exact intent admitted before dispatch."""
    from tars.agentic.objective.objective_result_fence import argument_digest

    for reference, pending in (state.get(_PENDING) or {}).items():
        if (pending.get("checkout_call_id") != call_id
                or pending.get("turn_uid") != state.get("_current_turn_uid")
                or pending.get("acknowledged")):
            continue
        if argument_digest(args) != pending.get("checkout_arguments_digest"):
            return
        receipt = parse_checkout_receipt(output)
        if receipt is not None:
            if receipt["returncode"] == 0:
                acknowledge_review_push(state, reference, pending)
            elif review_push_was_rejected(pending, receipt):
                record_unapplied_review_push(state, reference, pending)
        return


def review_push_snapshot_reference(state, args):
    from tars.agentic.pull_requests.pr_work_scope import canonical_pr

    try:
        reference = canonical_pr(args.get("pr"), state)
    except ValueError:
        return None
    pending = pending_review_push(state, reference)
    if (pending is not None and args.get("known_head_ref_oid") == pending["head"]
            and args.get("known_base_ref_oid") is None):
        return reference
    return None


def verified_review_push_changes(state, output, call_id):
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work

    selection = selected_pr_work(state)
    if selection is None:
        return {}
    reference = selection["reference"]
    pending = pending_review_push(state, reference)
    if pending is None:
        return {}
    try:
        target = json.loads(output)
    except ValueError:
        return {}
    if (not isinstance(target, dict) or str(target.get("url", "")).casefold() != reference
            or target.get("state") != "OPEN" or target.get("headRefName") != pending["head_ref"]
            or target.get("headRepository") != pending["head_repository"]):
        return {}
    head = target.get("headRefOid")
    delta = target.get("reviewDelta")
    includes_push = head == pending["head"] or (
        isinstance(head, str) and target.get("filesComplete") is True
        and isinstance(delta, dict) and delta.get("fromHeadRefOid") == pending["head"]
        and delta.get("toHeadRefOid") == head and delta.get("mergeBaseRefOid") == pending["head"]
    )
    if includes_push:
        return review_push_changes(state, reference, {
            **pending, "acknowledged": True, "snapshot_call_id": call_id, "snapshot_head": head,
        })
    return {}
