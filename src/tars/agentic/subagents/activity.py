"""Observable child work, without classifying task success or interrupting execution."""
from __future__ import annotations

import hashlib
import json

from tars.agentic.evidence.invocation_output import credential_redacted_output

_FILE_TOOLS = frozenset({"Write", "MultiFileBulkStrReplace", "Delete"})


def record_activity(child, transcript, iteration, summary):
    from tars.agentic.objective.objective_result_fence import safe_origin
    from tars.agentic.subagents.progress import PROGRESS_TOOL_NAME, progress_context
    from tars.agentic.subagents.replay_context import EVIDENCE_TOOL_NAMES

    previous = child.get("_subagent_activity") or {}
    counts = dict(previous.get("counts") or {
        "source_receipts": 0, "distinct_source_receipts": 0, "repeated_source_receipts": 0,
        "retrieval_calls": 0, "file_change_calls": 0, "shell_calls": 0, "planning_calls": 0,
    })
    seen = child.setdefault("_subagent_activity_seen", set())
    first = child.get("_subagent_activity_exchange", 0) + 1
    count = (len(transcript) - 1) // 2
    recent = list(previous.get("recent_source_receipts") or [])
    new_sources = repeated_sources = retrievals = file_changes = notes = 0
    for exchange in range(first, count + 1):
        call, result = transcript[exchange * 2 - 1:exchange * 2 + 1]
        name = call["name"]
        if name in EVIDENCE_TOOL_NAMES:
            counts["retrieval_calls"] += 1
            retrievals += 1
            continue
        if name in {PROGRESS_TOOL_NAME, "TodoWrite"}:
            counts["planning_calls"] += 1
            notes += 1
            continue
        arguments = json.loads(call["arguments"])
        output = str(result.get("output", ""))
        fingerprint = hashlib.sha256(json.dumps(
            [name, arguments, output], sort_keys=True, ensure_ascii=False,
        ).encode()).hexdigest()
        counts["source_receipts"] += 1
        if fingerprint in seen:
            counts["repeated_source_receipts"] += 1
            repeated_sources += 1
        else:
            counts["distinct_source_receipts"] += 1
            new_sources += 1
            seen.add(fingerprint)
        if name in _FILE_TOOLS:
            counts["file_change_calls"] += 1
            file_changes += 1
        if name == "Shell":
            counts["shell_calls"] += 1
        safe_args = safe_origin({"name": name, "arguments": arguments})["arguments"]
        recent.append({
            "exchange": exchange, "call_id": call["call_id"], "tool": name,
            "arguments_excerpt": credential_redacted_output(json.dumps(safe_args))[:240],
            "output_excerpt": credential_redacted_output(output)[:500],
            "output_chars": len(output),
        })
    note = credential_redacted_output(summary)[:2000]
    kind = (
        "file_change_receipts" if file_changes else "model_note" if notes
        else "source_receipts" if new_sources else "repeated_source_receipts" if repeated_sources
        else "evidence_retrieval" if retrievals else previous.get("kind", "starting")
    )
    snapshot = {
        "iteration": iteration, "exchanges": count, "kind": kind, "counts": counts,
        "recent_source_receipts": recent[-4:], "model_note": note,
        "working_state": progress_context(child),
        "qualification": "Observed tool activity and model-linked notes, not verified progress. "
        "File-change calls may fail; Shell calls may be read-only. Inspect receipts and artifacts.",
    }
    changed = (
        kind != previous.get("kind") or file_changes > 0
        or note != previous.get("model_note", "")
        or snapshot["working_state"] != previous.get("working_state")
    )
    child["_subagent_activity"] = snapshot
    child["_subagent_activity_exchange"] = count
    return snapshot, changed


def publish_activity(child, task_id, transcript, iteration, summary):
    snapshot, changed = record_activity(child, transcript, iteration, summary)
    if task_id:
        from tars.agentic.subagents.registry import publish_task_activity

        publish_task_activity(
            task_id, child.get("session_id"), child.get("_local_process_cancellation"),
            snapshot, transcript, changed=changed,
        )
    return snapshot
