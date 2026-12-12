"""Recover admitted calls and publish completed remote receipts."""
from copy import deepcopy


def source_tool_call(call):
    source = call.get("source_call", call)
    return call["call_id"], source["name"], source.get("args") or {}


def _dispatch_iteration(state):
    model = state.get("_active_model_runtime") or {}
    iteration = model.get("iteration") if model.get("turn_id") == state.get("_current_turn_id") else None
    # The main loop publishes an approved pre-model batch at iteration zero.
    if state.get("_executing_approved_pending_batch"):
        iteration = 0
    return iteration if type(iteration) is int and iteration >= 0 else None


def bind_source_calls(state, batch, original_names, original_args):
    """Preserve admission inputs separately when executor transport rewrites them."""
    iteration = _dispatch_iteration(state)
    for call in batch:
        call["source_iteration"] = iteration
        source = {
            "name": (original_names or {}).get(call["call_id"], call["name"]),
            "args": (original_args or {}).get(call["call_id"], call.get("args") or {}),
        }
        call.pop("source_call", None)
        if source["name"] != call["name"] or source["args"] != (call.get("args") or {}):
            call["source_call"] = deepcopy(source)


def checkpoint_interrupted_siblings(state, batch, results):
    """Publish completed siblings before unwinding a mixed dispatch."""
    from tars.agentic.objective.objective_result_fence import record_tool_evidence_and_checkpoint

    by_id = {result["tool_call_id"]: result for result in results}
    completed = [call for call in batch if call[0] in by_id]
    if not completed:
        return
    record_tool_evidence_and_checkpoint(
        state, iteration=_dispatch_iteration(state), batch=completed,
        tool_results=[by_id[call[0]] for call in completed],
        user_text=state.get("_pending_user_text") or state.get("user_text") or "",
        recovered=True,
    )


def checkpoint_local_siblings(state, batch, results):
    """Keep local outcomes durable while the IDE owns the remaining calls."""
    from tars.runtime_context import turn_scratch

    if not results:
        return
    registered = state.get("_server_nonexecuted_results") or {}
    denied = {r["tool_call_id"]: r for r in results if registered.get(r["tool_call_id"]) is r}
    checkpoint_interrupted_siblings(state, batch, results)
    if denied:
        # The final batch fence still needs the original non-execution receipts.
        state.setdefault("_server_nonexecuted_results", {}).update(denied)
    turn_scratch(state).setdefault("_published_siblings", {}).update(
        (r["tool_call_id"], r) for r in results if not r.get("objective_stale")
    )


def record_recovered_tool_results(state, results, user_text, *, batch=()):
    if not results:
        return
    from tars.agentic.objective.objective_result_fence import record_tool_evidence_and_checkpoint
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.server.remote_tool_inbox_state import drain_inbox_results, inbox_results

    calls = {
        call["call_id"]: call
        for pending_batch in state.get("_tool_calls_pending") or [] for call in pending_batch
    }
    calls.update({call["call_id"]: call for call in batch})
    call_ids = {result["tool_call_id"] for result in results}
    if not call_ids <= calls.keys():
        raise ObjectiveRuntimeError(
            "missing_result_origin", "partial tool results lack their original dispatch arguments",
        )
    groups = {}
    for result in results:
        # Old outboxes have no recorded iteration. Keep it unknown instead of
        # joining the preceding batch and invalidating otherwise current reads.
        iteration = calls[result["tool_call_id"]].get("source_iteration")
        if iteration is not None and (type(iteration) is not int or iteration < 0):
            raise ObjectiveRuntimeError("invalid_operation", "invalid dispatched tool iteration")
        groups.setdefault(iteration, []).append(result)
    for iteration, completed in groups.items():
        record_tool_evidence_and_checkpoint(
            state, iteration=iteration,
            batch=[source_tool_call(calls[result["tool_call_id"]]) for result in completed],
            tool_results=completed, user_text=user_text, recovered=True,
        )
    remaining = [result["tool_call_id"] for result in inbox_results(state)
                 if result["tool_call_id"] in call_ids]
    if remaining:
        drain_inbox_results(state, remaining)


def last_recorded_iteration(state):
    turn_id = state.get("_current_turn_id")
    recorded = (state.get("_tool_evidence_by_turn") or {}).get(str(turn_id)) or []
    return max((
        entry["iteration"] for entry in [*recorded, *(state.get("_turn_function_chain") or [])]
        if entry.get("turn_id") == turn_id and not entry.get("inherited")
        and type(entry.get("iteration")) is int
    ), default=0)
