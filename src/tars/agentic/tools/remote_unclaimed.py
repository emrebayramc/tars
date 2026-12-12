"""Settle only calls for which execution never became authorized."""
from tars.agentic.objective.objective_result_fence import receipt_owner
from tars.server.remote_tool_inbox_state import (
    inbox_results,
    pending_tool_call_ids,
    rollback_inbox_results,
    store_inbox_results,
)
from tars.server.session_store import session_persistence_authority


def settle_unclaimed(state, broker, candidates, turn_ref, *, restored=False):
    from tars.agentic.tools.remote_tool_bridge import (
        TurnSupersededError,
        _execution_receipt_call_ids,
        _preflight_failed_call_ids,
        _turn_was_invalidated,
    )
    from tars.execution_policy import binding_for_state, policy_for_state

    if not candidates:
        return
    owner = receipt_owner(state)
    with session_persistence_authority(owner) as allowed:
        if not allowed or _turn_was_invalidated(state, turn_ref):
            raise TurnSupersededError()
        missing = candidates & pending_tool_call_ids(owner)
        missing -= {r["tool_call_id"] for r in inbox_results(owner)}
        missing -= _execution_receipt_call_ids(owner, missing)
        missing -= set(owner.get("_remote_tool_leases") or {})
        if restored:
            if not policy_for_state(owner).configured:
                return
            binding = binding_for_state(owner)
            missing -= set(binding.manifests) if binding else set()
            reason = "The original execution authorization did not survive restart; fresh authorization is required."
        else:
            missing &= _preflight_failed_call_ids(owner, missing)
            reason = "IDE preflight failed before this call obtained an execution lease."
        turn_id = owner["_current_turn_id"]
        calls = (owner.get("_remote_tool_execution_by_turn") or {}).get(str(turn_id), {}).get("calls", {})
        previous = {cid: calls[cid].get("status") for cid in missing if cid in calls}
        results = [{
            "tool_call_id": cid, "content": "BLOCKED: " + reason, "is_error": True,
            "execution_status": "not_executed",
            **({"shell_execution": {"state": "not_executed", "code": None, "output_truncated": False}}
               if calls[cid]["name"] == "Shell" else {}),
        } for cid in previous]
        if not results:
            return
        accepted = store_inbox_results(owner, results, turn_id=turn_id)
        for r in accepted:
            calls[r["tool_call_id"]]["status"] = "not_executed"
        try:
            journal = owner.get("_session_journal")
            if callable(journal):
                recorded = journal({"kind": "remote_results", "turn_id": turn_id,
                                    "turn_uid": owner["_current_turn_uid"], "results": accepted})
                if recorded is False:
                    raise TurnSupersededError()
        except BaseException:
            rollback_inbox_results(owner, accepted)
            for cid, status in previous.items():
                calls[cid]["status"] = status
            raise
        broker.publish(accepted)
