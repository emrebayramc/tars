from __future__ import annotations

import pytest

from tars.agentic.objective.objective_reducer import ValidationContext, reduce_objective_state
from tars.agentic.objective.objective_state import (
    AttachEvidence,
    ChangeFocus,
    CreateNode,
    Criterion,
    Node,
    ObjectiveState,
    Operation,
    RecordTurn,
    ResolveInterpretation,
    ReviseNode,
    Revision,
    Source,
    TransitionNode,
)

SESSION = "SUKy1pRY8azk7X1i0N6wwcWm"


def operation(state, action, *, turn="198", op_id=None, revision=None):
    return Operation(
        session_id=SESSION, id=op_id or f"op-{state.revision}",
        expected_revision=state.revision if revision is None else revision,
        source=Source(turn_id=turn), action=action,
    )


def context(turn="198", *, authorized=True, evidence=(), checks=()):
    return ValidationContext(
        source_turn_id=turn,
        authorized_user_turn_ids=frozenset({turn}) if authorized else frozenset(),
        known_evidence_ids=frozenset(evidence), accepted_checks=frozenset(checks),
    )


def apply(state, action, **kwargs):
    result = reduce_objective_state(state, operation(state, action), context(**kwargs))
    assert result.status == "applied", result.error
    return result.state


def root_state():
    state = ObjectiveState(session_id=SESSION)
    return apply(state, CreateNode(node=Node(
        id="lift", outcome="improve local model tier lift", source=Source(turn_id="198"),
        criteria=[Criterion(
            id="gain", description="Comparable evidence establishes lift improvement",
        )],
    )))


def child(state, node_id="diagnostic", *, required=True):
    return apply(state, CreateNode(node=Node(
        id=node_id, parent_id="lift", outcome="Inspect saved comparisons", required=required,
        source=Source(turn_id="198"),
        criteria=[Criterion(id="report", description="Report findings")],
    )))










def test_superseded_step_with_evidence_is_not_pruned():
    state = child(root_state())
    state = apply(state, AttachEvidence(
        node_id="diagnostic", evidence_id="observed",
    ), evidence=["observed"])
    state = apply(state, TransitionNode(
        node_id="diagnostic", status="superseded", reason="new direction",
    ))
    assert state.nodes["diagnostic"].evidence_ids == ["observed"]




def test_classifier_failure_keeps_correction_pending_until_atomic_resolution():
    state = child(root_state())
    state = apply(state, RecordTurn(
        interpretation_id="correction-198",
        user_text="our main objective was to improve model tier lift",
    ))
    state = apply(state, ResolveInterpretation(
        interpretation_id="correction-198", resolution="needs_clarification",
        error_ref="classifier-runtimeerror",
    ))
    assert not state.mutation_allowed
    blocked = reduce_objective_state(
        state, operation(state, ChangeFocus(root_id="lift")), context(),
    )
    assert blocked.status == "invalid_operation"
    correction = ResolveInterpretation(
        interpretation_id="correction-198", resolution="correction",
        revision=Revision(
            node_id="lift", outcome="improve local model tier lift",
            criteria=[Criterion(id="gain", description="Verified comparable lift improvement")],
            constraints=["Local experiments only; no repository delivery"],
        ),
    )
    denied = reduce_objective_state(state, operation(state, correction), context(authorized=False))
    assert denied.status == "invalid_operation"
    assert not denied.state.mutation_allowed
    state = apply(state, correction)
    assert state.mutation_allowed
    assert state.nodes["diagnostic"].status == "pending"
    assert state.nodes["lift"].constraints == ["Local experiments only; no repository delivery"]
    assert ObjectiveState.model_validate_json(state.model_dump_json()) == state




def test_evidence_and_criteria_revision_history_survive_round_trip():
    state = root_state()
    state = apply(state, AttachEvidence(node_id="lift", evidence_id="old"), evidence=["old"])
    state = apply(state, AttachEvidence(node_id="lift", evidence_id="new", supersedes="old"),
                  evidence=["new"])
    state = apply(state, ReviseNode(revision=Revision(
        node_id="lift", outcome="Improve lift on local data",
        criteria=[Criterion(id="new-gain", description="New approved comparison")],
    )))
    restored = ObjectiveState.model_validate_json(state.model_dump_json())
    assert restored == state
    assert restored.nodes["lift"].evidence_ids == ["new"]
    assert restored.history[0].operation.action.node.criteria[0].id == "gain"
    assert restored.history[2].operation.action.supersedes == "old"


@pytest.mark.parametrize("failure", ["session", "source", "authorization", "parent"])
def test_invalid_sources_and_relationships_leave_state_unchanged(failure):
    state = root_state()
    node = Node(id="new", outcome="New work", source=Source(turn_id="198"),
                criteria=[Criterion(id="done", description="Done")])
    if failure == "parent":
        node.parent_id = "absent"
    op = operation(state, CreateNode(node=node))
    if failure == "session":
        op.session_id = "another-session"
    ctx = context(turn="wrong" if failure == "source" else "198",
                  authorized=failure != "authorization")
    before = state.model_dump_json()
    result = reduce_objective_state(state, op, ctx)
    assert result.status == "invalid_operation"
    assert state.model_dump_json() == before
    assert result.state == state


def test_optional_detour_and_empty_acceptance_checks():
    state = child(root_state(), required=False)
    state = apply(state, AttachEvidence(node_id="lift", evidence_id="gain"), evidence=["gain"])
    empty = operation(state, TransitionNode(
        node_id="lift", status="completed", reason="empty receipt list",
        completion_evidence={"gain": []},
    ))
    assert reduce_objective_state(state, empty, context()).status == "invalid_operation"
    state = apply(state, TransitionNode(
        node_id="lift", status="completed", reason="improvement independently verified",
        completion_evidence={"gain": ["gain"]},
    ), evidence=["gain"], checks=[("lift", "gain", "gain")])
    assert state.nodes["diagnostic"].status == "pending"
    assert state.nodes["lift"].status == "completed"
