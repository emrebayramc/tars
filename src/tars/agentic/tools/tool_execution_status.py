"""Server-owned execution status for tools rejected before dispatch."""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

internal_checkout_call_ids: ContextVar[frozenset[str]] = ContextVar(
    "internal_checkout_call_ids", default=frozenset(),
)


def delegated_tool_block(state, name, call_id=None):
    names = (state or {}).get("_delegated_tool_names")
    if names is not None and name not in names:
        if name == "CheckoutCommand" and call_id in internal_checkout_call_ids.get():
            return None
        return "BLOCKED: this tool is not available to the delegated worker"
    return None

def mark_server_nonexecuted(state: dict[str, Any] | None, result: dict[str, Any]):
    if state is not None:
        state.setdefault("_server_nonexecuted_results", {})[result["tool_call_id"]] = result
    return result


def server_nonexecuted_result(state: dict[str, Any] | None, call_id: str, content: str):
    return mark_server_nonexecuted(
        state, {"role": "tool", "tool_call_id": call_id, "content": content},
    )


def server_nonexecuted_ids(state, calls, results):
    registered = state.get("_server_nonexecuted_results") or {}
    dispatches = (
        (state.get("_remote_tool_execution_by_turn") or {})
        .get(str(state.get("_current_turn_id")), {})
        .get("calls", {})
    )
    return frozenset(
        call_id for call_id, name, _ in calls
        if (call_id in registered and registered[call_id] is results.get(call_id)) or (
            (dispatch := dispatches.get(call_id)) and dispatch.get("name") == name
            and dispatch.get("status") == "not_executed" and dispatch.get("execution_receipt_at") is None
        )
    )


def consume_server_nonexecuted_ids(state, calls, results):
    nonexecuted = server_nonexecuted_ids(state, calls, results)
    registered = state.get("_server_nonexecuted_results") or {}
    for call_id, _, _ in calls:
        registered.pop(call_id, None)
    if not registered:
        state.pop("_server_nonexecuted_results", None)
    return nonexecuted
