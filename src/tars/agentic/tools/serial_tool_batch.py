"""Account for calls not yet dispatched when a serialized batch is interrupted."""
from contextvars import ContextVar

from tars.agentic.objective.objective_result_fence import argument_digest, record_tool_evidence_and_checkpoint
from tars.agentic.tools.tool_execution_status import server_nonexecuted_result

_tail = ContextVar("serial_tool_tail", default=())


def dispatch_tail():
    return list(_tail.get())


def record_undispatched(state, tail, iteration):
    if not tail:
        return
    results = []
    batch = []
    for item in tail:
        cid, name = item["call_id"], item["name"]
        # An invocation that never started needs no persisted command or secrets.
        batch.append((cid, name, {"undispatched_arguments_sha256": item["arguments_sha256"]}))
        results.append(server_nonexecuted_result(
            state, cid, "BLOCKED: Not executed. An earlier call interrupted this serialized batch.",
        ))
    try:
        record_tool_evidence_and_checkpoint(
            state, iteration=iteration, batch=batch, tool_results=results,
            user_text=state.get("_pending_user_text") or state.get("user_text") or "", recovered=True,
        )
    finally:
        registered = state.get("_server_nonexecuted_results") or {}
        for result in results:
            if registered.get(result["tool_call_id"]) is result:
                registered.pop(result["tool_call_id"])


def execute_serial_batch(execute, batch, cwd, on_progress, state, turn_ref):
    from tars.agentic.tools.remote_tool_bridge import RemoteToolResultsDeadlineExceededError
    from tars.agentic.tools.remote_tool_recovery import _dispatch_iteration, checkpoint_local_siblings

    outer = _tail.get()
    descriptors = tuple({"call_id": cid, "name": name, "arguments_sha256": argument_digest(args)}
                        for cid, name, args in batch)
    completed = []
    for i, call in enumerate(batch):
        remaining = descriptors[i + 1:]
        token = _tail.set(remaining + outer)
        try:
            results = execute([call], cwd, on_progress, state, turn_ref)
            if remaining and state and (state.get("_remote_execution_required")
                                        or state.get("_tool_result_queue") is not None):
                checkpoint_local_siblings(state, [call], results)
            completed.extend(results)
        except RemoteToolResultsDeadlineExceededError:
            from tars.agentic.tools.remote_tool_recovery import checkpoint_interrupted_siblings

            checkpoint_interrupted_siblings(state, batch, completed)
            record_undispatched(state, remaining, _dispatch_iteration(state))
            raise
        finally:
            _tail.reset(token)
    return completed
