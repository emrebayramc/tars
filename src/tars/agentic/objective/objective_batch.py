"""Commit a batch's planning phase before admitting its execution phase."""
from __future__ import annotations

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_storage import storage_for_state
from tars.agentic.tools.tool_execution_status import server_nonexecuted_result


def prepare_objective_phase(batch, cwd, on_progress, state, turn_ref):
    """Run already-admitted planning before asking approval for dependent tools."""
    from tars.agentic.tools.tool_batch_mutation import reject_mixed_mutations
    from tars.agentic.tools.tool_call_identity import unique_tool_calls
    from tars.execution_policy import admission

    batch = unique_tool_calls(batch)
    controls = [call for call in batch if call[1] == "UpdateObjectiveTree"]
    if not controls or len(controls) == len(batch):
        return None
    rejected = reject_mixed_mutations(batch, state)
    if rejected is not None:
        return batch, rejected, []
    if any(admission(state, call_id, name, args, cwd)[0] == "ask"
           for call_id, name, args in controls):
        return None
    return _execute_objective_phase(batch, cwd, on_progress, state, turn_ref)


def _execute_objective_phase(batch, cwd, on_progress, state, turn_ref):
    from tars.agentic.objective.objective_result_fence import require_origin
    from tars.agentic.tools.tool_batch_entry import execute_tool_batch

    controls = [call for call in batch if call[1] == "UpdateObjectiveTree"]
    tools = [call for call in batch if call[1] != "UpdateObjectiveTree"]
    results = execute_tool_batch(controls, cwd, on_progress, state, turn_ref)
    storage = storage_for_state(state) if state is not None else None
    tree = storage.runtime(state.get("session_id") or state.get("id")).resume() if storage else None
    committed = {
        receipt.operation.source.call_id for receipt in tree.history
        if receipt.operation.source.turn_id == state.get("_current_turn_uid")
    } if tree is not None else set()
    block = None
    if any(call_id not in committed for call_id, _, _ in controls) or any(
        result.get("objective_stale") or result.get("is_error")
        or result.get("execution_status") == "not_executed" for result in results
    ):
        block = (
            "BLOCKED: Objective updates were not all accepted; no dependent tools "
            "executed. Inspect their results before issuing further work."
        )
    elif state is not None and state.get("_objective_model_origin") is not None:
        try:
            require_origin(state, state["_objective_model_origin"], tree=tree)
        except ObjectiveRuntimeError as error:
            # Local reads need no execution authority, and file edits written in
            # the same response as the plan were written for it: run them under
            # the committed revision now instead of spending another model step.
            if not (_runs_under_committed_plan(tools, controls, state) and _restamp_origin(state)):
                block = (
                    "BLOCKED: Objective updates changed execution authority; a fresh "
                    f"model step is required before dependent tools execute. {error}"
                )
    if block is not None:
        results.extend(
            server_nonexecuted_result(state, call_id, block) for call_id, _, _ in tools
        )
        by_id = {result["tool_call_id"]: result for result in results}
        return batch, [by_id[call_id] for call_id, _, _ in batch], []
    return controls, results, tools


_LOCAL_READ_TOOLS = frozenset({"Read", "Grep", "Glob", "FileOutline", "ReadSkill", "SemanticSearch"})


# File edits only: Shell can do anything, and deletions and deliveries keep
# their own batches.
_WORKSPACE_EDIT_TOOLS = frozenset({"Write", "MultiFileBulkStrReplace"})


def _runs_under_committed_plan(tools, controls, state):
    """Whether the batch's other tools may run under the plan it just committed.

    Reads always may. File edits may too, unless the batch is a review, which
    only observes: the model wrote them in the same response as the plan, and
    with any restrictions that plan records.
    """
    if _observation_only(tools, state):
        return True
    if state.get("_review_task") or not tools:
        return False
    from tars.agentic.objective.objective_runtime import observation_tools_for_state

    allowed = (observation_tools_for_state(state) & _LOCAL_READ_TOOLS) | _WORKSPACE_EDIT_TOOLS
    return all(name in allowed for _, name, _ in tools)


def _observation_only(tools, state):
    from tars.agentic.objective.objective_runtime import observation_tools_for_state

    allowed = observation_tools_for_state(state) & _LOCAL_READ_TOOLS
    return bool(tools) and all(name in allowed for _, name, _ in tools)


def _restamp_origin(state):
    from uuid import uuid4

    from tars.agentic.objective.objective_result_fence import capture_origin, require_origin

    try:
        origin = capture_origin(
            state, f"model:{uuid4()}", allow_pending_answer_only=True, primary_context=True,
        )
        if origin is None:
            return False
        require_origin(state, origin)
    except ObjectiveRuntimeError:
        return False
    state["_objective_model_origin"] = origin
    return True


def execute_objective_first_batch(batch, cwd, on_progress, state, turn_ref):
    from tars.agentic.tools.tool_batch_entry import execute_tool_batch

    _, results, tools = _execute_objective_phase(batch, cwd, on_progress, state, turn_ref)
    if tools:
        results.extend(execute_tool_batch(tools, cwd, on_progress, state, turn_ref))
    by_id = {result["tool_call_id"]: result for result in results}
    return [by_id[call_id] for call_id, _, _ in batch]
