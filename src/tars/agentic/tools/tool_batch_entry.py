"""Admission and result fencing for the public tool-batch entry point."""
from __future__ import annotations

from tars.agentic.tools.remote_tool_recovery import checkpoint_local_siblings
from tars.agentic.tools.tool_availability import record_tool_availability
from tars.agentic.tools.tool_batch_mutation import reject_mixed_mutations
from tars.agentic.tools.tool_execution_status import delegated_tool_block
from tars.agentic.turn.turn_outcome import record_first_tool_result


def execute_tool_batch(batch, cwd, on_progress, state=None, turn_ref=None):
    from tars.agentic.objective.objective_result_fence import execute_fenced_batch
    from tars.agentic.tools.guidance_publication import has_guidance_mutation, publish_guidance_results
    from tars.agentic.tools.tool_batch import _execute_tool_batch_impl
    from tars.agentic.tools.tool_call_identity import unique_tool_calls
    from tars.execution_approval import nonexecuted_result
    from tars.execution_policy import policy_block
    from tars.remote_execution_capabilities import remote_tool_unavailable
    from tars.server.repository_context import remote_policy_context_block

    batch = unique_tool_calls(batch)
    mixed_mutations = reject_mixed_mutations(batch, state)
    if mixed_mutations is not None:
        return mixed_mutations
    if any(name == "UpdateObjectiveTree" for _, name, _ in batch) and any(
        name != "UpdateObjectiveTree" for _, name, _ in batch
    ):
        from tars.agentic.objective.objective_batch import execute_objective_first_batch

        return execute_objective_first_batch(batch, cwd, on_progress, state, turn_ref)
    if len(batch) > 1 and (has_guidance_mutation(batch, cwd, state)
                           or any(name == "SaveProjectContext" for _, name, _ in batch)):
        from tars.agentic.tools.serial_tool_batch import execute_serial_batch

        return execute_serial_batch(execute_tool_batch, batch, cwd, on_progress, state, turn_ref)
    denied, admitted = [], []
    for call_id, name, args in batch:
        block = remote_tool_unavailable(state, name, args) or delegated_tool_block(
            state, name, call_id,
        ) or policy_block(
            state, call_id, name, args, cwd, publish=True,
        )
        if not block:
            block = remote_policy_context_block(state)
        if block:
            denied.append(nonexecuted_result(state, call_id, name, args, block))
        else:
            admitted.append((call_id, name, args))
    if not denied:
        results = execute_fenced_batch(
            _execute_tool_batch_impl, batch, cwd, on_progress, state, turn_ref,
        )
        record_first_tool_result(state, results)
        record_tool_availability(state, {cid: name for cid, name, _ in batch}, results, on_progress)
        publish_guidance_results(state, batch, results, cwd)
        return results
    if admitted and state and (state.get("_remote_execution_required") or state.get("_tool_result_queue") is not None):
        checkpoint_local_siblings(state, batch, denied)
    executed = execute_fenced_batch(
        _execute_tool_batch_impl, admitted, cwd, on_progress, state, turn_ref,
    ) if admitted else []
    by_id = {result["tool_call_id"]: result for result in denied + executed}
    record_first_tool_result(state, executed)
    record_tool_availability(state, {cid: name for cid, name, _ in admitted}, executed, on_progress)
    publish_guidance_results(state, admitted, executed, cwd)
    return [by_id[call_id] for call_id, _, _ in batch]
