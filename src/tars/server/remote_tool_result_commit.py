"""Commit authorized remote tool results to the durable inbox."""

from __future__ import annotations

from typing import Any

from tars.server.remote_result_observations import result_digest
from tars.server.remote_tool_inbox import (
    RemoteToolWaitCancelledError,
    accept_tool_results,
    ensure_result_broker,
    pending_tool_call_ids,
)
from tars.server.remote_tool_lease import (
    consume_committed_remote_tool_leases,
    validate_and_complete_remote_tool_leases,
)
from tars.server.server_context import ServerContext
from tars.server.session_store import session_save_lock


def commit_remote_tool_results(
    ctx: ServerContext, state: dict[str, Any], *, session_id: str, turn_id: int | None,
    submitted_results: list[dict[str, Any]], lease_tokens: dict[str, str],
) -> dict[str, Any]:
    with session_save_lock(session_id):
        if state.get("_session_deleted") or ctx.sessions.get(session_id) is not state:
            return {"ok": True, "ignored": True, "reason": "session not found"}
        calls = ((state.get("_remote_tool_execution_by_turn") or {}).get(str(turn_id)) or {}).get("calls") or {}
        submitted = {r["tool_call_id"]: r for r in submitted_results
                     if isinstance(r, dict) and isinstance(r.get("tool_call_id"), str)}
        if len(submitted) != len(submitted_results):
            return {"ok": False, "reason": "invalid tool result identities"}
        committed = [cid for cid, result in submitted.items()
                     if (digest := (calls.get(cid) or {}).get("committed_result_digest"))
                     and digest == result_digest(result)]
        remaining = {cid: r for cid, r in submitted.items() if cid not in committed}
        response = {"ok": True, "already_committed_call_ids": committed, "accepted_call_ids": []}
        if not remaining:
            return response
        if turn_id != state.get("_current_turn_id") or (
            not state.get("_turn_in_flight") and state.get("_tool_result_queue") is None
        ):
            return {**response, "ignored": True, "ignored_call_ids": list(remaining),
                    "reason": "no pending tool execution"}
        pending = pending_tool_call_ids(state)
        if state.get("_tool_result_queue") is None:
            if not pending:
                if not committed:
                    return {"ok": False, "ignored": True, "reason": "worker_dead",
                            "detail": "No pending tool calls remain for this result."}
                return {**response, "ignored": True, "ignored_call_ids": list(remaining),
                        "reason": "no matching pending tool calls"}
            try:
                ensure_result_broker(state)
            except RemoteToolWaitCancelledError:
                return {**response, "ignored": True, "ignored_call_ids": list(remaining),
                        "reason": "no pending tool execution"}
        eligible = {
            cid for cid in remaining.keys() & pending
            if not (calls.get(cid) or {}).get("committed_result_digest")
            and (calls.get(cid) or {}).get("status") != "not_executed"
        }
        results = validate_and_complete_remote_tool_leases(
            state, turn_id=turn_id, results=[r for cid, r in remaining.items() if cid in eligible],
            lease_tokens=lease_tokens, consume=False,
        )
        try:
            accepted, reason = accept_tool_results(state, results, turn_id=turn_id) if results else ([], None)
        except RemoteToolWaitCancelledError:
            return {**response, "ignored": True, "ignored_call_ids": list(remaining),
                    "reason": "no pending tool execution"}
        if accepted:
            consume_committed_remote_tool_leases(
                state, turn_id=turn_id, results=accepted, lease_tokens=lease_tokens,
            )
        ids = [r["tool_call_id"] for r in accepted]
        lost = sorted(eligible - {r["tool_call_id"] for r in results})
        ignored = sorted(remaining.keys() - set(ids) - set(lost))
        return {**response, "accepted_call_ids": ids, "lost_lease_call_ids": lost,
                "ignored_call_ids": ignored, **({"ignored": True} if not ids else {}),
                **({"reason": reason or ("lease not owned" if lost else "no matching pending tool calls")}
                   if not ids else {})}
