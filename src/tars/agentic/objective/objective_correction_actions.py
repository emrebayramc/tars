"""Translate a verified correction into a root revision and compatible child changes."""
from __future__ import annotations

from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    ResolveInterpretation,
    Revision,
    TransitionNode,
)


def _revised_root_constraints(root, transition):
    from tars.agentic.objective.conversation_transition import active_constraint_refs

    root_refs = active_constraint_refs({"_canonical_constraints": root.constraints})
    retired = {
        *transition.superseded_constraints,
        *(root_refs[ref] for ref in transition.superseded_constraint_refs if ref in root_refs),
    }
    return list(dict.fromkeys([
        *(text for text in root.constraints if text.strip() not in retired),
        *(text for text in transition.response_constraints if text.strip()),
    ]))


def _descendant_parent_ids(tree, node, root_id):
    parent_id = node.parent_id
    while parent_id is not None and parent_id != root_id:
        yield parent_id
        parent_id = tree.nodes[parent_id].parent_id


def correction_cleanup_actions(tree, compatible_node_ids):
    from tars.agentic.objective.objective_semantics import unfinished_descendants

    root_id = tree.focused_root_id
    retained = set(compatible_node_ids)
    retire = [
        (depth, node) for depth, node in unfinished_descendants(tree)
        if node.id not in retained or any(
            ancestor_id not in retained
            for ancestor_id in _descendant_parent_ids(tree, node, root_id)
        )
    ]
    actions = [
        TransitionNode(
            node_id=node.id, status="superseded",
            reason="User corrected the overall objective",
        ) for _, node in sorted(retire, key=lambda pair: pair[0], reverse=True)
    ]
    if tree.active_node_id == root_id:
        actions.append(ChangeFocus(root_id=root_id, active_node_id=None))
    return actions


def verified_correction_action(tree, root, item, transition, superseded, outcome,
                               compatible_node_ids):
    if outcome == root.outcome and _revised_root_constraints(root, transition) == root.constraints:
        return ResolveInterpretation(
            interpretation_id=item.id, resolution="continuation",
            superseded_interpretation_ids=superseded,
        )
    criteria = [
        criterion.model_copy(update={"description": outcome})
        if criterion.id == "request" and criterion.description == root.outcome else criterion
        for criterion in root.criteria
    ]
    revision = ResolveInterpretation(
        interpretation_id=item.id, resolution="correction",
        superseded_interpretation_ids=superseded,
        revision=Revision(
            node_id=root.id, outcome=outcome, criteria=criteria,
            constraints=_revised_root_constraints(root, transition),
        ),
    )
    actions = [revision, *correction_cleanup_actions(tree, compatible_node_ids)]
    return ChangeSet(actions=actions) if len(actions) > 1 else revision
