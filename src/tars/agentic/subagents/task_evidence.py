"""Read-only inspection of immutable child transcript snapshots."""
from __future__ import annotations

import json


def inspect_task_evidence(task, exchange, field, start, length):
    from tars.agentic.subagents.checkpoint import IncompleteTask
    from tars.agentic.subagents.exploration_contract import ExplorationResult
    from tars.agentic.subagents.replay_context import retrieve_evidence

    source = task.evidence_transcript
    if source is None and isinstance(task.result, IncompleteTask):
        source = task.result.transcript
    if source is None:
        if not isinstance(task.result, ExplorationResult):
            return {"ok": False, "error": "Task evidence unavailable."}
        from tars.agentic.subagents.receipt_projection import exploration_evidence_receipt

        return exploration_evidence_receipt(
            task.task_id, str(task.result), exchange=exchange, field=field, start=start, length=length,
        )
    transcript = list(source)
    count = (len(transcript) - 1) // 2
    redacted = False
    if type(exchange) is int and 1 <= exchange <= count:
        from tars.agentic.evidence.invocation_output import credential_redacted_output
        from tars.agentic.objective.objective_result_fence import safe_origin

        index = exchange * 2 - 1
        call = transcript[index]
        safe_call, safe_result = dict(call), dict(transcript[index + 1])
        arguments = json.loads(call["arguments"])
        safe_call["arguments"] = json.dumps(safe_origin({
            "name": call["name"], "arguments": arguments,
        })["arguments"], ensure_ascii=False)
        safe_result["output"] = credential_redacted_output(str(safe_result.get("output", "")))
        redacted = safe_call != call or safe_result != transcript[index + 1]
        transcript[index:index + 2] = [safe_call, safe_result]
    exact = retrieve_evidence(transcript, {
        "exchange": exchange, "field": field, "start": start, "length": length,
    })
    if exact.startswith("ERROR:"):
        return {"ok": False, "error": exact}
    return {"ok": True, "task_id": task.task_id, "evidence": {
        **json.loads(exact), "redacted": redacted,
    }}
