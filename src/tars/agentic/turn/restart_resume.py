"""Resume an agentic turn after the backend was restarted mid-flight.

Entry points: `resume_after_remote_tool_dispatch(state)` when a remote tool
result is still owed, and `resume_after_model_call(state)` when the worker
died inside a model call with nothing outstanding.

This is the agentic-side counterpart to `tars.server.session_recovery`. The
recovery module decides WHICH sessions to resume; this module knows HOW
to resume a single one: wait on the new in-memory `_tool_result_queue`
for the IDE's POST, fold the result into the persisted function chain,
then re-enter the main agentic loop with `_restart_resume_mode=True`
so it does not wipe the chain on entry.

Restart recovery and approval continuation have distinct durable inputs.
Keep this boundary separate from the `pending_tool` approval path in the loop.
"""

from __future__ import annotations

import logging
from typing import Any

from tars.runtime_context import turn_resources

_log = logging.getLogger("tars.agentic.turn.restart_resume")


def resume_after_remote_tool_dispatch(state: dict[str, Any]) -> None:
    """Resume a turn killed while waiting on a remote tool result.

    Preconditions:
      - `state["_tool_calls_pending"]` is a non-empty list of batches.
      - `state["_tool_result_queue"]` is a fresh `queue.Queue`.
      - `state["_pending_user_text"]` is the original user message (set by
        `_run_turn` before the worker died).
      - `state["_turn_function_chain"]` holds the partial chain from
        before the restart (persisted to disk via the session_store
        allowlist).

    Postconditions on success:
      - The IDE's tool result is recorded in `_turn_function_chain` and
        `_turn_evidence_rounds_by_turn` via
        `record_recovered_tool_results`.
      - `_tool_calls_pending` has the consumed batch removed.
      - The main agentic loop continues, or waits for client-owned model
        credentials after the tool result is durably recorded.

    If no IDE claimed a pending call before the receipt deadline, the caller
    retains the batch and suspends the turn until its results arrive. An
    acknowledged call whose completion callback times out still interrupts.
    """
    from tars.agentic.tools.remote_tool_bridge import (
        RemoteToolResultsDeadlineExceededError,
        _remote_tool_results_deadline_s,
        _wait_remote_tool_results,
        remote_tool_timeout_interruption_message,
    )
    from tars.agentic.tools.remote_tool_recovery import record_recovered_tool_results, source_tool_call
    from tars.server.remote_tool_inbox_state import abandon_remote_tool_wait
    from tars.server.stream_state import _record_interrupted_turn
    from tars.turn_steering import steering_lock

    expected_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
    user_text = state.get("_pending_user_text") or state.get("user_text") or ""
    pending_batches = state.get("_tool_calls_pending") or []
    if not pending_batches:
        raise RuntimeError("restart recovery found no pending remote-tool batch")

    last_batch = pending_batches[-1]
    if not isinstance(last_batch, list) or not last_batch:
        raise RuntimeError("restart recovery found a malformed pending remote-tool batch")

    batch_tuples = [
        source_tool_call(item)
        for item in last_batch
        if isinstance(item, dict) and item.get("call_id")
    ]
    if not batch_tuples:
        raise RuntimeError("restart recovery found no call IDs in the pending remote-tool batch")
    from tars.agentic.tools.serial_tool_batch import record_undispatched

    dispatches = (
        (state.get("_remote_tool_execution_by_turn") or {})
        .get(str(state.get("_current_turn_id")), {})
        .get("calls", {})
    )
    for cid, _, _ in batch_tuples:
        dispatch = dispatches.get(cid) or {}
        if dispatch.get("undispatched_tail"):
            record_undispatched(state, dispatch["undispatched_tail"], dispatch.get("source_iteration"))
            break

    tool_result_queue = state.get("_tool_result_queue")
    if tool_result_queue is None:
        raise RuntimeError("restart recovery could not create the remote-tool result queue")

    deadline_s = _remote_tool_results_deadline_s(batch_tuples)
    sid = state.get("session_id") or state.get("id") or "?"
    _log.info(
        "resume: sid=%s waiting on %d tool result(s) deadline=%ds",
        sid, len(batch_tuples), int(deadline_s),
    )

    try:
        from tars.agentic.turn.wait_steering import install_wait_responder

        install_wait_responder(state)
        remote_results = _wait_remote_tool_results(
            tool_result_queue,
            state,
            turn_ref=None,
            deadline_s=deadline_s,
            expected_call_ids=[tc_id for tc_id, _, _ in batch_tuples],
        )
    except RemoteToolResultsDeadlineExceededError as exc:
        _log.warning("resume: sid=%s tool-result wait timed out: %s", sid, exc)
        with steering_lock(state):
            if (state.get("_current_turn_uid"), state.get("_turn_token")) != expected_turn:
                return
            if exc.classification == "no_execution_receipt":
                raise
            record_recovered_tool_results(state, exc.partial_results, user_text, batch=last_batch)
            if not abandon_remote_tool_wait(state, exc.missing_call_ids, expected_turn=expected_turn):
                return
            _record_interrupted_turn(
                state,
                assistant_text=(
                    remote_tool_timeout_interruption_message(state)
                    + " This occurred after backend recovery."
                ),
                reason=(
                    "remote_tool_preflight_failed"
                    if exc.classification == "preflight_failed"
                    else "remote_tool_results_deadline"
                ),
                detail=str(exc),
            )
            state["_error_logged_to_history"] = True
        return
    except RuntimeError as exc:
        raise RuntimeError(
            f"restart recovery could not wait for remote-tool results: {exc}"
        ) from exc

    record_recovered_tool_results(state, remote_results, user_text, batch=last_batch)
    from tars.server.remote_tool_inbox_state import remove_completed_pending_tool_calls

    remove_completed_pending_tool_calls(state, remote_results)
    turn_resources(state).signal_sse and turn_resources(state).signal_sse()

    if not state.get("_tool_calls_pending"):
        from tars.server.client_model_recovery import (
            client_model_connection_needed,
            client_model_resume_supported,
            suspend_client_model_resume,
        )

        if client_model_connection_needed(state) and client_model_resume_supported(state):
            suspend_client_model_resume(state)
            return
    _continue_agentic_turn(state, user_text)


def resume_after_model_call(state: dict[str, Any]) -> None:
    """Resume a turn killed inside a model call, with no tool result owed.

    Preconditions:
      - `state["_tool_calls_pending"]` is empty, so nothing has to be awaited
        before the next model call.
      - `state["_pending_user_text"]` is the original user message (set by
        `_run_turn` before the worker died).
      - `state["_turn_function_chain"]` holds the partial chain, rehydrated
        from `_tool_evidence_by_turn` by
        `tars.server.session_helpers._rehydrate_in_flight_chain`.

    A model call that died produced no side effects, so re-entering the loop
    replays the recorded chain and asks for the next step again. A local tool
    that died with the server is recorded with an unknown outcome first.
    The turn keeps its id, objective, task list and verbatim evidence.
    That is what separates this from the user resending "continue" as a fresh
    turn: a fresh turn inherits the chain as its *oldest* entries, which makes
    them the first the replay budget demotes to stubs, so the model pays for
    the tokens without being able to read what it already did.
    """
    if state.get("_tool_calls_pending"):
        _log.warning(
            "resume_after_model_call: a tool batch is still pending — "
            "resume_after_remote_tool_dispatch owns this session"
        )
        return
    user_text = str(state.get("_pending_user_text") or state.get("user_text") or "")
    if not user_text.strip():
        _log.warning(
            "resume_after_model_call: no pending user text — cannot rebuild the turn input"
        )
        return
    from tars.agentic.tools.interrupted_local_calls import record_interrupted_calls

    record_interrupted_calls(state, user_text)
    sid = state.get("session_id") or state.get("id") or "?"
    chain = state.get("_turn_function_chain") or []
    _log.info(
        "resume: sid=%s continuing turn %r mid-model-call with %d chain entr(ies)",
        sid, state.get("_current_turn_id"), len(chain),
    )
    _continue_agentic_turn(state, user_text)


def _continue_agentic_turn(state: dict[str, Any], user_text: str) -> None:
    """Re-enter the agentic loop for the turn already in progress.

    `_restart_resume_mode` keeps `run_agentic_turn` from wiping the partial
    chain on entry. The assistant message is appended here because the normal
    owner of that step is `tars.server.server_support._run_turn`, which is not on
    the stack for a resumed turn — without it the turn would keep its `pending`
    status forever even after the loop produced an answer.
    """
    from tars.agentic.turn.turn_loop import run_agentic_turn
    from tars.agentic.turn.turn_state import finalize_assistant_message

    state["_restart_resume_mode"] = True
    try:
        run_agentic_turn(state, user_text)
    finally:
        state.pop("_restart_resume_mode", None)
    finalize_assistant_message(state)


