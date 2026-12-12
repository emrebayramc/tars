"""Run repository operations on the executor that owns the checkout."""
from __future__ import annotations

import json
import subprocess
import uuid
from typing import Any


class CheckoutUnavailableError(RuntimeError):
    """The selected remote executor cannot perform checkout operations."""


def uses_remote_checkout(state: dict[str, Any] | None) -> bool:
    return bool(state and (
        state.get("_remote_execution_required") or state.get("_tool_result_queue") is not None
    ))


def new_checkout_call_id() -> str:
    return "checkout-" + uuid.uuid4().hex


def checkout_arguments(argv, cwd, *, timeout, read_only):
    return {
        "argv": argv, "_execution_cwd": cwd, "timeout_seconds": timeout,
        "_checkout_read_only": read_only,
    }


def parse_checkout_receipt(output):
    if not isinstance(output, str):
        return None
    try:
        receipt = json.loads(output)
    except json.JSONDecodeError:
        return None
    if (not isinstance(receipt, dict) or type(receipt.get("returncode")) is not int
            or not isinstance(receipt.get("stdout"), str)
            or not isinstance(receipt.get("stderr"), str)):
        return None
    return receipt


def _run_local_review_push(argv, cwd, state, call_id, timeout, read_only):
    from tars.agentic.pull_requests.pr_review_push import record_unapplied_review_push, review_push_dispatch_changes
    from tars.agentic.pull_requests.pr_scope_persistence import persist_pr_work_scope
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work
    from tars.local_processes import collect_local_process, start_local_process
    from tars.server.remote_tool_inbox import remote_tool_dispatch_allowed
    from tars.turn_steering import steering_lock

    with steering_lock(state):
        turn_token = state.get("_turn_token")
        args = checkout_arguments(argv, cwd, timeout=timeout, read_only=read_only)
        changes = review_push_dispatch_changes(state, call_id, args)
        if not changes:
            return None
        selection = changes["_requested_pr_target"]
        reference = selection["reference"]
        intent = changes["_pending_pr_review_pushes"][reference]
        persist_pr_work_scope(state, **changes)
    with steering_lock(state):
        try:
            managed = (
                start_local_process(argv, cwd, state, turn_token, call_id)
                if remote_tool_dispatch_allowed(state) and selected_pr_work(state) is selection else None
            )
        except OSError:
            record_unapplied_review_push(state, reference, intent)
            raise
        if managed is None:
            record_unapplied_review_push(state, reference, intent)
            raise CheckoutUnavailableError("Turn ended before the local push started.")
    stdout, stderr, outcome = collect_local_process(managed, timeout)
    if outcome["state"] != "exited":
        return {"returncode": -1, "stdout": stdout,
                "stderr": f"Local checkout outcome: {outcome['state']}\n{stderr}"}
    return {"returncode": outcome["code"], "stdout": stdout, "stderr": stderr}


def run_checkout_command(
    argv: list[str], cwd: str, state: dict[str, Any] | None = None, *,
    timeout: int = 120, read_only: bool = False, call_id: str | None = None,
) -> dict[str, Any]:
    """Internal argv transport; never interpret an absent/partial receipt as success."""
    from tars.execution_policy import policy_for_state

    if policy_for_state(state).configured:
        raise CheckoutUnavailableError(
            "BLOCKED: Checkout requires approval of its exact future command "
            "(nonretryable); no operation executed. Outer delivery approval is not authority."
        )
    if not uses_remote_checkout(state):
        if state is not None and call_id is not None:
            receipt = _run_local_review_push(argv, cwd, state, call_id, timeout, read_only)
            if receipt is not None:
                return receipt
        result = subprocess.run(
            argv, cwd=cwd, capture_output=True, text=True, check=False, timeout=timeout,
        )
        return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}

    from tars.remote_execution_capabilities import remote_tool_unavailable

    unavailable = remote_tool_unavailable(state, "CheckoutCommand")
    if unavailable:
        raise CheckoutUnavailableError(unavailable)

    from tars.agentic.tools.remote_tool_bridge import RemoteToolResultsDeadlineExceededError
    from tars.agentic.tools.tool_batch_entry import execute_tool_batch as _execute_tool_batch
    from tars.agentic.tools.tool_execution_status import internal_checkout_call_ids

    call_id = call_id or new_checkout_call_id()
    expected_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
    token = internal_checkout_call_ids.set(internal_checkout_call_ids.get() | {call_id})
    try:
        results = _execute_tool_batch(
            [(call_id, "CheckoutCommand", checkout_arguments(
                argv, cwd, timeout=timeout, read_only=read_only,
            ))], cwd, None, state, turn_ref=expected_turn[1],
        )
    except RemoteToolResultsDeadlineExceededError as error:
        from tars.server.remote_tool_inbox_state import retire_unleased_review_pushes

        if call_id in error.missing_call_ids:
            retire_unleased_review_pushes(state, {call_id}, expected_turn=expected_turn)
        raise
    finally:
        internal_checkout_call_ids.reset(token)
    registered = state.get("_server_nonexecuted_results") or {}
    registered.pop(call_id, None)
    if not registered:
        state.pop("_server_nonexecuted_results", None)
    output = results[0]["content"] if results else "missing checkout receipt"
    receipt = parse_checkout_receipt(output)
    if receipt is None:
        raise RuntimeError(f"Invalid checkout executor receipt: {output}")
    return receipt
