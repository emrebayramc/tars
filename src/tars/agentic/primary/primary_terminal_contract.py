"""Commit all primary terminal planning decisions at one revision."""
from __future__ import annotations

import json
import logging
from hashlib import sha256

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_storage import storage_for_state
from tars.agentic.objective.objective_tool import execute_objective_update
from tars.agentic.objective.objective_work_view import ObjectiveContractError
from tars.agentic.primary.primary_terminal_work import work_selection_actions
from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
from tars.agentic.pull_requests.delivery_records import has_root_stop_evidence
from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")


def validate_terminal_proposal(decision, state):
    work = decision.work_selection
    # A requested suggestion outside the finished work waits for the user to pick it.
    separate_offer = (
        decision.status != "working" and decision.follow_up_requested
        and decision.next_action_kind == "execute" and decision.next_action_scope == "new_goal"
        and decision.next_action_basis in {"additional_confidence", "behavior_change"}
        and not (work and work.next_work is not None)
    )
    proposal_repair = turn_scratch(state).get("_terminal_proposal_repair")
    if proposal_repair:
        issue, requested = proposal_repair
        allowed = {"input", "approval"} if issue == "unselected_user_choice" else {"input", "none"}
        if (decision.status == "working" or (decision.next_action_kind not in allowed
                                               and not (requested and separate_offer))
                or (work and work.next_work is not None)):
            raise ObjectiveContractError(
                "invalid_acceptance", "a rejected proposal cannot become selected work during correction",
                issue=issue,
            )
    if decision.next_action_kind in {"input", "approval"} and (
        decision.status == "working" or work and work.next_work is not None
    ):
        raise ObjectiveContractError(
            "invalid_acceptance", "do not select work before the user chooses or approves it",
            issue="unselected_user_choice",
        )
    if decision.next_action_kind == "execute" and not separate_offer:
        if decision.next_action_basis == "behavior_change":
            raise ObjectiveContractError(
                "invalid_acceptance",
                "changing the requested behavior needs a user decision, not an executable continuation",
                issue="unselected_behavior_change",
            )
        if decision.next_action_basis == "additional_confidence":
            raise ObjectiveContractError(
                "invalid_acceptance", "additional confidence is not unfinished delivery work",
                issue="optional_follow_up",
            )
        if decision.next_action_basis is None and primary_scope_for_state(state) is not None:
            raise ObjectiveContractError(
                "invalid_acceptance", "identify the basis for this executable proposal",
                issue="missing_action_basis",
            )


def _validate_root_decision(decision, state, *, completion_ids=()):
    scope = primary_scope_for_state(state)
    work = decision.work_selection
    assessment = decision.delivery_assessment
    assessment_status = assessment.status if assessment is not None else None
    impact = assessment.next_action_impact if assessment is not None else None
    current = assessment.current_decision.strip() if assessment is not None else ""
    root_wide_reason = (
        decision.next_action_kind == "none" and bool(decision.no_next_action_reason.strip())
        and (decision.no_next_action_scope == "root"
             or decision.no_next_action_scope is None and decision.execution_scope == "goal")
    )
    goal_final = decision.execution_scope == "goal" and decision.status in {"completed", "blocked", "needs_input"}
    requested_follow_up = (
        decision.status != "working" and decision.follow_up_requested
        and decision.next_action_kind == "none"
        and decision.execution_scope != "answer" and assessment_status != "not_applicable"
    )
    tree = root = None
    same_goal_offer = decision.next_action_kind == "execute" and decision.next_action_scope != "new_goal"
    if same_goal_offer or (
        scope and (goal_final or root_wide_reason or requested_follow_up or assessment_status == "delivered")
    ):
        storage = storage_for_state(state)
        tree = storage.runtime(state.get("session_id") or state.get("id")).resume() if storage else None
        root = tree.nodes.get(tree.focused_root_id) if tree else None
        if tree and scope and scope.get("root_id") and scope["root_id"] != tree.focused_root_id:
            raise ObjectiveRuntimeError("revision_conflict", "focused root changed before terminal admission")
    finishing_root = root is not None and root.id in completion_ids
    if (scope and root is not None and root.status not in {"completed", "cancelled", "superseded"}
            and assessment_status == "delivered" and not finishing_root):
        raise ObjectiveContractError(
            "invalid_acceptance", "bind the existing evidence for the claimed root delivery or narrow the assessment",
            issue="missing_root_completion", root_id=root.id, revision=tree.revision,
            criteria=[c.id for c in root.criteria],
        )
    if scope and scope.get("root_id") and goal_final:
        settled = root is not None and (
            root.status in {"completed", "cancelled", "superseded"}
            or root.id in completion_ids
        )
        root_blocked = (
            decision.status == "blocked" and assessment_status == "blocked"
            and has_root_stop_evidence(state, assessment)
            and decision.next_action_kind != "execute"
            and not (work is not None and work.next_work is not None)
        )
        needs_user = (
            decision.status == "needs_input" and decision.next_action_kind in {"input", "approval"}
        )
        user_stopped = decision.no_next_action_scope == "user_limit" and not decision.follow_up_requested
        if not (
            settled or root_blocked or needs_user or user_stopped or scope.get("retained_settled_root")
        ):
            raise ObjectiveContractError(
                "invalid_acceptance",
                "the authorized goal is unfinished; continue feasible work or establish "
                "a blocker covering all remaining work",
                issue="unfinished_authorized_work",
            )
    if (scope is not None
            and assessment_status not in {None, "not_applicable"}
            and not current):
        raise ObjectiveContractError(
            "invalid_acceptance", "recorded root decision is missing",
            issue="invalid_root_decision",
        )
    if decision.next_action_kind == "none":
        if tree is None:
            unfinished_root = bool(scope and scope.get("root_id") and not scope.get("retained_settled_root"))
        else:
            unfinished_root = root is not None and root.status not in {"completed", "cancelled", "superseded"}
        selecting_work = work is not None and work.next_work is not None
        evidenced_root_stop = (
            scope is not None and root_wide_reason and not selecting_work
            and assessment_status == "blocked"
            and has_root_stop_evidence(state, assessment)
        )
        if requested_follow_up and tree and unfinished_root and not (finishing_root or evidenced_root_stop):
            from tars.agentic.objective.objective_semantics import unfinished_descendants

            if decision.execution_scope == "step":
                from tars.agentic.primary.primary_work_state import request_step_node

                step = request_step_node(tree, scope)
                nodes = ([step, *(node for _, node in unfinished_descendants(tree, step.id))]
                         if step else [])
            else:
                nodes = [node for _, node in unfinished_descendants(tree)]
            pending = [node.id for node in nodes if node.required and node.id not in completion_ids
                       and node.status not in {"completed", "cancelled", "superseded"}]
            if pending:
                raise ObjectiveContractError(
                    "invalid_acceptance", "the requested follow-up must account for remaining required work",
                    issue="required_follow_up", required_nodes=pending,
                )
        if scope is not None and root_wide_reason and (
            selecting_work
            or assessment_status == "in_progress"
            or (unfinished_root and not (finishing_root or evidenced_root_stop))
        ):
            raise ObjectiveContractError(
                "invalid_acceptance",
                "a global no-action reason requires a settled root or a concrete root blocker, "
                "without selecting more work",
                issue="unscoped_no_next_action",
            )
        if impact is not None:
            raise ObjectiveContractError(
                "invalid_acceptance", "no action can carry a decision impact",
                issue="invalid_root_decision",
            )
        if assessment_status == "delivered" and tree is not None and not (
            root is not None and (root.status == "completed" or finishing_root)
        ):
            raise ObjectiveContractError(
                "invalid_acceptance", "assessment must reflect the unfinished root",
                issue="invalid_root_decision",
            )
        return
    if not same_goal_offer:
        return
    if tree is None:
        if scope is not None:
            raise ObjectiveRuntimeError("storage_disabled", "Objective Tree storage is disabled")
        return
    if root is None and scope is None:
        return
    if assessment is None or assessment.status == "not_applicable" or impact is None:
        raise ObjectiveContractError(
            "invalid_acceptance", "same-goal work needs a root decision impact",
            issue="missing_root_decision",
        )
    if root is not None and root.status not in {
        "completed", "cancelled", "superseded",
    } and assessment.status == "delivered":
        raise ObjectiveContractError(
            "invalid_acceptance", "assessment must reflect the unfinished root",
            issue="invalid_root_decision",
        )
    criterion_ids = {criterion.id for criterion in root.criteria} if root is not None else set()
    if impact.root_criterion_id not in criterion_ids:
        raise ObjectiveContractError(
            "invalid_acceptance", "next action does not name a focused-root criterion",
            issue="invalid_root_criterion", expected_criterion_ids=sorted(criterion_ids),
        )
    if not current or not impact.decision_at_stake.strip():
        raise ObjectiveContractError(
            "invalid_acceptance", "root decision description is missing",
            issue="invalid_root_decision",
        )
    branches = (impact.if_supports, impact.if_not)
    if any(
        not branch.decision.strip()
        or (branch.changes_decision and branch.decision.strip() == current)
        or (not branch.changes_decision and branch.decision.strip() != current)
        for branch in branches
    ) or not any(branch.changes_decision for branch in branches):
        raise ObjectiveContractError(
            "invalid_acceptance", "next action must change the root decision in a stated outcome",
            issue="invalid_root_decision",
        )


def _terminal_update_args(tree, constraints, work, expected_revision, turn_uid, call_id):
    if work is not None and work.completions:
        # Completing work can change the focus or criteria used to translate it.
        for receipt in reversed(tree.history):
            operation = receipt.operation
            if (operation.source.turn_id, operation.source.call_id) == (turn_uid, call_id):
                recorded = (operation.intake_transition or {}).get("primary_update")
                if not isinstance(recorded, dict):
                    raise ObjectiveRuntimeError(
                        "pending_checkpoint", "the original terminal update is unavailable",
                    )
                return recorded
    actions = []
    if constraints is not None:
        actions.append({
            "kind": "set_user_constraints",
            **constraints.model_dump(exclude={"expected_revision"}),
        })
    if work is not None:
        actions.extend(work_selection_actions(work, tree))
    return {"expected_revision": expected_revision, "actions": actions}


# A hand-written completion record refused for one of these reasons is only
# bookkeeping gone wrong: a citation that does not resolve to a usable result, a
# mistyped step ID, or a root left open. When TARS can verify the delivery itself, its own record
# replaces the refused one instead of a second model call.
_RECORD_ISSUES = frozenset({
    "ineligible_observation", "unknown_call", "stale_read", "failed_execution",
    "unconfirmed_execution", "ambiguous_observation", "reported_execution_failure",
    "saved_evidence_index", "criterion_mismatch", "unfinished_child",
    "unfinished_authorized_work", "missing_root_completion", "unknown_node",
})


def commit_terminal_contract(decision, state):
    if decision is None:
        return
    try:
        _commit_terminal_contract(decision, state)
    except ObjectiveContractError as error:
        written = (decision.work_selection, decision.delivery_assessment)
        if not _use_verified_record(decision, state, error):
            raise
        try:
            _commit_terminal_contract(decision, state)
        except ObjectiveRuntimeError as second:
            _log.info("terminal record fallback refused: %s", str(second)[:600])
            decision.work_selection, decision.delivery_assessment = written
            raise error from None


def _use_verified_record(decision, state, error) -> bool:
    from tars.agentic.primary.primary_auto_completion import fill_delivered_completion, with_answered_request

    if error.details.get("issue") not in _RECORD_ISSUES or decision.work_selection is None:
        return False
    written = decision.work_selection
    decision.work_selection = None
    if fill_delivered_completion(decision, state) or (
        # Without the mistyped record, the answer to a request that changed nothing closes it.
        error.details.get("issue") == "unknown_node" and with_answered_request(decision, None, state)[1]
    ):
        _log.info("terminal record replaced by verified completion after %s", error.details.get("issue"))
        return True
    decision.work_selection = written
    return False


def _commit_terminal_contract(decision, state):
    from tars.agentic.primary.primary_auto_completion import fill_delivered_completion, with_answered_request
    from tars.agentic.pull_requests.pr_review_profile import require_review_snapshot_for_completion
    from tars.agentic.terminal.terminal_read_repair import require_supported_repair

    fill_delivered_completion(decision, state)
    written = decision.work_selection
    if written is not None and not written.completions and written.next_work is None:
        written = None
    if decision.execution_scope == "answer" and (
        written is not None or decision.status == "working" or decision.review_scope_action != "none"
    ):
        raise ObjectiveContractError(
            "invalid_acceptance", "an informational answer does not advance objective work",
            issue="answer_scope_work",
        )
    work, settled = with_answered_request(decision, written, state)
    if settled and decision.execution_scope == "answer" and decision.next_action_kind != "none":
        # An answer that settles its request leaves nothing to continue. What it
        # offers is a new goal that waits for the user to pick it.
        if decision.next_action_kind == "execute":
            decision.next_action_scope, decision.next_action_basis = "new_goal", None
    else:
        validate_terminal_proposal(decision, state)
    require_supported_repair(state, decision)
    require_review_snapshot_for_completion(state, decision)
    constraints = decision.constraint_selection
    scope = primary_scope_for_state(state)
    if scope and scope.get("retained_settled_root") and (
        (work is not None and (work.completions or work.next_work is not None))
        or (decision.next_action_kind == "execute" and decision.next_action_scope != "new_goal")
    ):
        raise ObjectiveContractError(
            "invalid_acceptance", "the prior root is settled; no current work is selected",
            issue="settled_root_work",
        )
    if constraints is None and work is None:
        _validate_root_decision(decision, state)
        return
    if scope is None:
        raise ObjectiveRuntimeError("invalid_operation", "planning needs current primary work")
    revisions = {
        selection.expected_revision for selection in (constraints, work)
        if selection is not None
    }
    if len(revisions) != 1:
        raise ObjectiveRuntimeError(
            "revision_conflict", "terminal restrictions and work must use the same revision",
        )
    storage = storage_for_state(state)
    if storage is None:
        raise ObjectiveRuntimeError("storage_disabled", "Objective Tree storage is disabled")
    tree = storage.runtime(state.get("session_id") or state.get("id")).resume()
    unknown = [
        completion.node_id for completion in (work.completions if work is not None else [])
        if completion.node_id is not None and completion.node_id not in tree.nodes
    ]
    if unknown:
        raise ObjectiveContractError(
            "invalid_acceptance", "completion names a step that does not exist", issue="unknown_node",
            unknown_node_ids=unknown, active_node_id=tree.active_node_id, root_id=tree.focused_root_id,
        )
    # Replaying the same decision must not acquire a new identity after a root change.
    selections = {
        "constraints": constraints.model_dump() if constraints is not None else None,
        "work": work.model_dump() if work is not None else None,
    }
    answer_evidence = any(
        not observation.source_call_ids
        for completion in work.completions for observation in completion.observations
    ) if work is not None else False
    source = turn_scratch(state).get("_terminal_response_source")
    if answer_evidence and (
        decision.status == "working"
        or not isinstance(source, dict)
        or source.get("turn_uid") != state.get("_current_turn_uid")
        or not isinstance(source.get("content_sha256"), str)
    ):
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "answer evidence needs a final decision and completed model response",
        )
    if answer_evidence:
        selections["answer_sha256"] = sha256(decision.answer.strip().encode()).hexdigest()
    identity = sha256(json.dumps(selections, sort_keys=True).encode()).hexdigest()[:24]
    turn_uid = state["_current_turn_uid"]
    call_id = f"terminal-contract:{turn_uid}:{identity}"
    args = _terminal_update_args(tree, constraints, work, next(iter(revisions)), turn_uid, call_id)
    _validate_root_decision(decision, state, completion_ids={
        action["node_id"] for action in args["actions"] if action["kind"] == "complete_node"
    })
    if decision.status == "blocked" and answer_evidence and any(
        action["kind"] == "complete_node"
        and (node := tree.nodes.get(action["node_id"])) is not None
        and node.parent_id is None
        for action in args["actions"]
    ):
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "a blocked update using answer evidence cannot close the root",
        )
    scratch = turn_scratch(state)
    if answer_evidence:
        scratch["_terminal_answer_evidence"] = {
            "turn_uid": turn_uid, "answer": decision.answer.strip(),
            "response_sha256": source["content_sha256"],
        }
    try:
        execute_objective_update(args, state, call_id)
    finally:
        scratch.pop("_terminal_answer_evidence", None)
