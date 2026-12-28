"""Record a delivered goal on the model's behalf.

A finished change whose last check passed needs no hand-written completion
record: TARS cites the request's own successful edits and that check. The edits
alone are enough when the user told TARS to stop there, whatever a check shows,
or when no command ran after them, none failed before, and the model, sent back
once, says again that the goal is finished.
Anything less certain (no edit, no passing check after the last edit, other open steps,
required follow-up, a blocker) is left for the model to record in full.

A request that changed nothing is delivered by its answer, so the answer
completes the work this same turn opened for it.
"""
from __future__ import annotations

import json
import logging

from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")


_TERMINAL = {"completed", "cancelled", "superseded"}
_EDIT_TOOLS = {"Write", "MultiFileBulkStrReplace", "Delete"}
_MAX_REFS = 16


def _confirmed_unchecked(state) -> bool:
    """Sent back once, the model finished again; no command failed or ran after the last edit."""
    from tars.agentic.objective.objective_evidence_tool import _successful_shell_status

    scratch = turn_scratch(state)
    if not (scratch.get("_goal_stop_repair_evidence") or scratch.get("_completion_rejection_used")):
        return False
    entries = [
        entry for entry in state.get("_turn_function_chain") or []
        if isinstance(entry, dict) and entry.get("turn_id") == state.get("_current_turn_id")
    ]
    edits = [i for i, entry in enumerate(entries) if entry.get("name") in _EDIT_TOOLS]
    runs = [i for i, entry in enumerate(entries) if entry.get("name") == "Shell"]
    return (
        bool(edits) and not any(i > edits[-1] for i in runs)
        and all(_successful_shell_status(state, entries[i]) for i in runs)
    )


def _earlier_entries(state, root) -> list[dict]:
    """What earlier turns did for this request, such as edits made before the user pressed Stop."""
    origins = state.get("_objective_result_origins") or {}
    return [
        entry for turn, chain in (state.get("_tool_evidence_by_turn") or {}).items()
        if str(turn) != str(state.get("_current_turn_id"))
        for entry in chain or []
        if isinstance(entry, dict) and not entry.get("inherited")
        and (origins.get(entry.get("call_id")) or {}).get("root_id") == root.id
    ]


def _verified_change_refs(state, user_stopped=False, root=None) -> list[str]:
    from tars.agentic.evidence.tool_evidence_ref import tool_evidence_ref
    from tars.agentic.objective.objective_evidence_tool import _successful_shell_status

    turn_id = state.get("_current_turn_id")
    entries = [
        entry for entry in (*(_earlier_entries(state, root) if root is not None else ()), *(
            entry for entry in state.get("_turn_function_chain") or []
            if isinstance(entry, dict) and entry.get("turn_id") == turn_id
        ))
        if isinstance(entry.get("call_id"), str)
        and not entry.get("is_error") and not entry.get("execution_status")
    ]
    edits = [i for i, entry in enumerate(entries) if entry.get("name") in _EDIT_TOOLS]
    if not edits:
        return []
    checks = [i for i, entry in enumerate(entries)
              if i > edits[-1] and entry.get("name") == "Shell"
              and _successful_shell_status(state, entry)]
    unchecked = user_stopped or _confirmed_unchecked(state)
    if not checks and not unchecked:
        return []
    # Cite only what completion admission accepts: a failed edit attempt (say,
    # text not found) is not proof, even when a later retry succeeded.
    citable = _citable_call_ids(state, [entries[i]["call_id"] for i in edits + checks[-1:]])
    edits = [i for i in edits if entries[i]["call_id"] in citable]
    checked = [entries[i]["call_id"] for i in checks[-1:] if entries[i]["call_id"] in citable]
    if not edits or not checked and not unchecked:
        return []
    picked = [entries[i]["call_id"] for i in edits][-(_MAX_REFS - 1):] + checked
    return [tool_evidence_ref(call_id) for call_id in picked]


def _citable_call_ids(state, call_ids) -> set[str]:
    from tars.agentic.objective.objective_work_view import ObjectiveContractError
    from tars.agentic.primary.primary_work_completion import _observation, _observation_index
    from tars.agentic.workspace.read_evidence import current_read_call_ids

    index = _observation_index(state)
    reads = current_read_call_ids(state)
    citable = set()
    for call_id in call_ids:
        try:
            _observation(state, call_id, index=index, current_reads=reads)
        except ObjectiveContractError:
            continue
        citable.add(call_id)
    return citable


def _short(text: str, limit: int = 200) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _requested_offer(decision) -> bool:
    return (
        decision.next_action_kind == "execute" and decision.follow_up_requested
        and decision.next_action_basis in {"additional_confidence", "behavior_change"}
    )


def final_goal_completion(decision) -> bool:
    """The answer reports the goal finished, with nothing of it left open.

    A suggestion for a distinct outcome (a new goal to run, wait for or ask
    about, such as a staging check) leaves the finished goal finished.
    """
    separate_goal = (
        decision.next_action_scope == "new_goal"
        and decision.next_action_kind in {"execute", "wait", "input"}
    )
    user_stopped = decision.no_next_action_scope == "user_limit"
    return not (
        decision.status != "completed"
        # "Do only this" is often called a step; it still finishes a request this turn opened.
        or not (decision.execution_scope == "goal" or decision.execution_scope == "step" and user_stopped)
        or not (decision.next_action_kind == "none" or _requested_offer(decision) or separate_goal)
        or decision.work_selection is not None
        or decision.review_scope_action != "none" or decision.blocker_call_id
        # "You asked for only this" explains a finished goal; any other reason may be a blocker.
        or decision.no_next_action_reason.strip() and not user_stopped
    )


def stopped_change(decision, state) -> bool:
    """The requested change was made, and the user told TARS to stop there."""
    return (
        decision.no_next_action_scope == "user_limit" and final_goal_completion(decision)
        and bool(_verified_change_refs(state, user_stopped=True))
    )


def fill_delivered_completion(decision, state) -> bool:
    """Fill work_selection and delivery_assessment for a verified delivery.

    Returns True when it filled them. The filled record then goes through the
    same validation and journal as a model-written one.
    """
    if decision is None:
        return False
    requested_offer = _requested_offer(decision)
    if not final_goal_completion(decision):
        _log.debug("auto_completion skipped: not a final goal completion")
        return False
    if decision.delivery_assessment is not None and decision.delivery_assessment.status != "delivered":
        _log.debug("auto_completion skipped: assessment not delivered")
        return False
    if turn_scratch(state).get("_terminal_proposal_repair"):
        _log.debug("auto_completion skipped: proposal under repair")
        return False
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.objective.objective_semantics import unfinished_descendants
    from tars.agentic.objective.objective_storage import storage_for_state
    from tars.agentic.primary.primary_terminal_work import (
        CriterionObservation,
        TerminalWorkSelection,
        WorkCompletion,
    )
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
    from tars.agentic.pull_requests.delivery_records import DeliveryAssessment

    scope = primary_scope_for_state(state)
    storage = storage_for_state(state)
    if not scope or scope.get("retained_settled_root") or storage is None:
        _log.debug("auto_completion skipped: no primary scope")
        return False
    try:
        tree = storage.runtime(state.get("session_id") or state.get("id")).resume()
    except ObjectiveRuntimeError:
        _log.debug("auto_completion skipped: objective state unavailable")
        return False
    # A restriction the model records with its ending is saved together with this record.
    restrictions = decision.constraint_selection
    if restrictions is not None and restrictions.expected_revision != tree.revision:
        _log.debug("auto_completion skipped: restrictions name another revision")
        return False
    root = tree.nodes.get(tree.focused_root_id)
    if root is None or root.status in _TERMINAL or scope.get("root_id") != root.id:
        _log.debug("auto_completion skipped: root not open")
        return False
    if decision.execution_scope == "step" and root.source.turn_id != state.get("_current_turn_uid"):
        _log.debug("auto_completion skipped: step of an earlier request")
        return False
    if not root.criteria:
        _log.debug("auto_completion skipped: root has no criteria")
        return False
    active = tree.nodes.get(tree.active_node_id) if tree.active_node_id else None
    open_steps = [node for _, node in unfinished_descendants(tree)]
    if any(active is None or node.id != active.id for node in open_steps):
        _log.debug("auto_completion skipped: other open steps")
        return False
    if active is not None and (active.id == root.id or active.parent_id != root.id
                               or not active.criteria):
        _log.debug("auto_completion skipped: active step shape")
        return False
    user_stopped = decision.no_next_action_scope == "user_limit"
    refs = _verified_change_refs(state, user_stopped, root)
    if not refs:
        _log.debug("auto_completion skipped: no verified change")
        return False

    def observations(node):
        return [
            CriterionObservation(criterion_id=c.id, evidence_kind="answer", source_call_ids=[])
            if c.evidence_kind == "answer" else
            CriterionObservation(criterion_id=c.id, evidence_kind="observation", source_call_ids=refs)
            for c in node.criteria
        ]

    outcome = (
        "the user asked TARS to stop there." if user_stopped else
        "no command was run after the last edit." if _confirmed_unchecked(state) else
        "the check run after the last edit passed."
    )
    reason = "Changed as requested; " + outcome
    completions = []
    if active is not None:
        completions.append(WorkCompletion(node_id=active.id, reason=reason, observations=observations(active)))
    completions.append(WorkCompletion(node_id=root.id, reason=reason, observations=observations(root)))
    decision.work_selection = TerminalWorkSelection(
        expected_revision=tree.revision, completions=completions, next_work=None,
    )
    if decision.delivery_assessment is None:
        decision.delivery_assessment = DeliveryAssessment(
            deliverable=_short(root.outcome), status="delivered", remaining="",
            current_decision="Delivered; " + outcome,
            next_action_impact=None,
        )
    if requested_offer:
        # The verified goal is over, so the suggestion the user asked for is a new one.
        decision.next_action_scope = "new_goal"
    return True


def answer_only_turn(decision, state) -> bool:
    """Nothing this turn ran could have changed the workspace or an outside system."""
    from tars.agentic.tools.tool_mutation import tool_can_mutate

    for entry in state.get("_turn_function_chain") or []:
        if entry.get("turn_id") != state.get("_current_turn_id"):
            continue
        if entry.get("mutation_paths"):
            return False
        # The model reports that these only looked something up for its explanation.
        if entry.get("name") in {"Shell", "Task", "MCPCallTool"} and decision.execution_scope == "answer":
            continue
        if tool_can_mutate(entry.get("name"), json.loads(entry.get("arguments_json") or "{}")):
            return False
    return True


def only_answers_can_deliver(root, state) -> bool:
    """Nothing run for this request so far could have changed anything."""
    from tars.agentic.tools.tool_mutation import tool_can_mutate

    return not any(
        origin.get("root_id") == root.id and tool_can_mutate(origin.get("name"), None)
        for origin in (state.get("_objective_result_origins") or {}).values()
    )


def with_answered_request(decision, work, state):
    """Return work plus the completions the final answer itself delivers, and
    whether the answer leaves nothing of its request open."""
    kind = decision.next_action_kind
    assessment = decision.delivery_assessment.status if decision.delivery_assessment is not None else None
    separate_offer = kind == "execute" and decision.next_action_scope == "new_goal"
    answer_offer = (
        decision.execution_scope == "answer" and kind in {"execute", "input", "approval"} and not separate_offer
    )
    # "delivered" next to a question means that only the offered extra waits for the user.
    finished = decision.status == "completed" or (
        decision.status == "needs_input" and answer_offer and assessment == "delivered"
    )
    if (not finished or decision.blocker_call_id or decision.review_scope_action != "none"
            or not (kind == "none" or separate_offer or answer_offer)
            or assessment not in {None, "delivered", "not_applicable"}
            or work is not None and (work.next_work is not None or decision.execution_scope != "goal")):
        return work, False
    from tars.agentic.objective.objective_semantics import unfinished_descendants
    from tars.agentic.objective.objective_storage import storage_for_state
    from tars.agentic.primary.primary_terminal_work import (
        CriterionObservation,
        TerminalWorkSelection,
        WorkCompletion,
        completion_node_id,
    )
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    scope = primary_scope_for_state(state)
    storage = storage_for_state(state)
    if not answer_only_turn(decision, state):
        return work, False
    if not scope or storage is None:
        return work, decision.next_action_basis != "required_work"
    if scope.get("retained_settled_root"):
        return work, True
    tree = storage.runtime(state.get("session_id") or state.get("id")).resume()
    root = tree.nodes.get(tree.focused_root_id)
    if (root is None or root.status in _TERMINAL or scope.get("root_id") != root.id
            or work is not None and work.expected_revision != tree.revision):
        return work, False
    written = list(work.completions) if work is not None else []
    recorded = {completion_node_id(completion, work, tree) for completion in written}
    open_steps = [node for _, node in unfinished_descendants(tree) if node.id not in recorded]
    if any(node.id != tree.active_node_id for node in open_steps):
        return work, False
    # Work an earlier message left open needs more than this answer, unless the
    # model says that the goal is reached and no work was ever done for it.
    delivers_earlier = decision.execution_scope == "goal" and only_answers_can_deliver(root, state)
    answered = [
        node for node in (*open_steps, root)
        if node.id not in recorded and node.criteria
        and (delivers_earlier or node.source.turn_id == state.get("_current_turn_uid"))
    ]
    if (not answered or any(node not in answered for node in open_steps)
            or answer_offer and root not in answered):
        return work, False
    return TerminalWorkSelection(
        expected_revision=tree.revision, next_work=None,
        completions=[*written, *(
            WorkCompletion(
                node_id=node.id, reason="The final answer is what was asked for.",
                observations=[
                    CriterionObservation(criterion_id=c.id, evidence_kind="answer", source_call_ids=[])
                    for c in node.criteria
                ],
            ) for node in answered
        )],
    ), root in answered
