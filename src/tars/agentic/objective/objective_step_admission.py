"""Admit tool calls against the currently committed Objective Tree step."""
from __future__ import annotations

from dataclasses import dataclass

from tars.agentic.objective.objective_storage import storage_for_state


@dataclass(frozen=True)
class ObjectiveStepBlock:
    message: str
    observation_ids: frozenset[str] = frozenset()

    def retained_calls(self, batch):
        return [call for call in batch if call[0] in self.observation_ids]

    def rejection(self, state, call_id):
        from tars.agentic.tools.tool_execution_status import server_nonexecuted_result

        return server_nonexecuted_result(state, call_id, self.message)


def objective_step_admission(state, batch) -> ObjectiveStepBlock | None:
    if state is None or not batch:
        return None
    storage = storage_for_state(state)
    if storage is None:
        return None
    sid = state.get("session_id") or state.get("id")
    tree = storage.runtime(sid).resume()
    from tars.agentic.objective.objective_admission import answer_only_scope
    from tars.agentic.objective.objective_runtime import observation_tools_for_state
    from tars.agentic.objective.objective_tool import control_only_root_receipt, tree_controls_read_only

    control_receipt = control_only_root_receipt(tree, state.get("_current_turn_uid"))
    if state.get("_executing_approved_pending_batch") and tree.active_node_id is not None:
        return None
    if control_receipt is not None and any(
        not (name == "UpdateObjectiveTree"
             and call_id == control_receipt.operation.source.call_id)
        for call_id, name, _ in batch
    ):
        return ObjectiveStepBlock(
            "BLOCKED: The requested scope change is committed. Report what changed "
            "and the next action; further tools require a later user turn."
        )
    if answer_only_scope(state, tree) and any(
        name not in observation_tools_for_state(state) | {"UpdateObjectiveTree"}
        for _, name, _ in batch
    ):
        return ObjectiveStepBlock(
            "BLOCKED: Answer-only work permits observation or root reconciliation only."
        )
    if tree.has_deferred_successor(state.get("_current_turn_uid")) and any(
        name not in {
            "UpdateObjectiveTree", "AskQuestion", "GetObjectiveConstraint",
            "ListInvocationEvidence",
        }
        for _, name, _ in batch
    ):
        return ObjectiveStepBlock(
            "BLOCKED: Commit the user-authorized successor objective before working "
            "on the previous focus; no operation executed."
        )
    if tree_controls_read_only(state):
        from tars.agentic.primary.primary_constraints import primary_scope_call

        allowed = observation_tools_for_state(state)
        if all(name in allowed or primary_scope_call(state, name, args)
               for _, name, args in batch):
            return None
        return ObjectiveStepBlock(
            "BLOCKED: Read-only work permits observation tools only; no operation executed."
        )
    if (state.get("_objective_delegation") or {}).get("primary_authority") is not None:
        return None
    if all(name in {"GetObjectiveConstraint", "ListObjectiveWork", "ListInvocationEvidence"}
           for _, name, _ in batch):
        return None
    if any(name in {"UpdateObjectiveTree", "NewPrDelivery"} for _, name, _ in batch):
        return None
    if tree.mutation_allowed and tree.focused_root_id and tree.active_node_id is None:
        from tars.agentic.objective.objective_delivery_criteria import is_delivery_head_check

        allowed = observation_tools_for_state(state)
        observations = [call for call in batch if call[1] in allowed or is_delivery_head_check(call)]
        if len(observations) == len(batch):
            return None
        # Questions must go through the turn's dedicated user-input pause.
        observation_ids = frozenset(
            call_id for call_id, name, _ in observations if name != "AskQuestion"
        )
        root = tree.nodes[tree.focused_root_id]
        if root.status in {"completed", "cancelled", "superseded"}:
            return ObjectiveStepBlock(
                "BLOCKED: The focused objective is terminal. Use UpdateObjectiveTree "
                "create_root to start user-authorized successor work; no operation executed.",
                observation_ids,
            )
        return ObjectiveStepBlock(
            "BLOCKED: No executable objective step is selected. Use UpdateObjectiveTree "
            "to create or select and focus a concrete child step, then retry this call; "
            "no operation executed.",
            observation_ids,
        )
    return None


def objective_step_block(state, batch) -> str | None:
    decision = objective_step_admission(state, batch)
    return decision.message if decision is not None else None


def execute_step_blocked_batch(
    decision: ObjectiveStepBlock, execute, batch, cwd, on_progress, state, turn_ref,
):
    """Execute only the calls retained by admission, preserving receipt order."""
    observations = decision.retained_calls(batch)
    executed = execute(observations, cwd, on_progress, state, turn_ref) if observations else []
    by_id = {result["tool_call_id"]: result for result in executed}
    return [
        by_id[call_id] if call_id in decision.observation_ids
        else decision.rejection(state, call_id)
        for call_id, _, _ in batch
    ]
