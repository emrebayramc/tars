"""Project execution facts beside citation IDs without interpreting tool output."""
from __future__ import annotations


def execution_provenance(state, call_id):
    state = state or {}
    receipt = (state.get("_shell_execution_by_source_call") or {}).get(call_id)
    external = (state.get("_external_invocation_evidence_by_source_call") or {}).get(call_id)
    if receipt is None and isinstance(external, dict) and external.get("started") is True:
        receipt = external.get("exit_status")
    result = {}
    if isinstance(receipt, dict):
        result["execution_receipt"] = {
            key: receipt[key] for key in (
                "state", "code", "output_truncated", "termination_observed", "metadata_error",
            ) if key in receipt
        }
        result["successful_execution"] = (
            receipt.get("state") == "exited"
            and type(receipt.get("code")) is int and receipt["code"] == 0
        )
        if receipt.get("state") == "unknown":
            result["execution_receipt_recovery"] = {
                "lookup_can_recover": False,
                "required_observation": "executor process/operation receipt",
                "reason": receipt.get("metadata_error") or "execution_outcome_unconfirmed",
            }
    if isinstance(external, dict) and external.get("reported_failure"):
        result.update(reported_execution_failure=True, successful_execution=False)
    return result
