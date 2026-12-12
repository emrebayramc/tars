"""Source references and requested ranges, separate from retrieval bookkeeping."""
from __future__ import annotations

import hashlib
import json

_RETAINED_CHARS = 18_000


def source_exchanges(transcript, start=1):
    from tars.agentic.subagents.progress import PROGRESS_TOOL_NAME
    from tars.agentic.subagents.replay_context import EVIDENCE_TOOL_NAMES

    return [
        exchange for exchange in range(start, (len(transcript) - 1) // 2 + 1)
        if transcript[exchange * 2 - 1]["name"] not in EVIDENCE_TOOL_NAMES | {PROGRESS_TOOL_NAME}
    ]


def _source(transcript, reference, delegation):
    exchange = reference.get("source_exchange")
    if exchange is None:
        return delegation, {"tool": "DelegatedEvidence"}
    if not 1 <= exchange <= (len(transcript) - 1) // 2:
        return None, {}
    call, result = transcript[exchange * 2 - 1:exchange * 2 + 1]
    value = call["arguments"] if reference["field"] == "arguments" else result.get("output", "")
    return str(value), {
        "source_call_id": call["call_id"], "tool": call["name"],
        "arguments_excerpt": str(call["arguments"])[:160],
    }


def _range(transcript, reference, delegation):
    value, identity = _source(transcript, reference, delegation)
    if value is None or hashlib.sha256(value.encode()).hexdigest() != reference["source_sha256"]:
        return None
    return {
        **reference, **identity, "total_chars": len(value),
        "text": value[reference["start"]:reference["end"]],
    }


def retain_retrieval(child, transcript, name, output, retrieval_exchange):
    """Pin the exact source slice just returned, not another copy of its envelope."""
    from tars.agentic.subagents.replay_context import EVIDENCE_TOOL_NAMES

    if name == "ListSubagentEvidence" or output.startswith("ERROR:"):
        return
    receipt = json.loads(output)
    exchange = receipt["exchange"] if name == "SubagentEvidence" else None
    field = receipt["field"] if name == "SubagentEvidence" else "output"
    if exchange is not None and transcript[exchange * 2 - 1]["name"] in EVIDENCE_TOOL_NAMES:
        return  # Exact legacy lookup remains available, but is not new source evidence.
    text = receipt["content"] if exchange is None else receipt[field]
    if not text:
        return
    reference = {
        "source_exchange": exchange, "field": field, "start": receipt["start"],
        "end": receipt["start"] + len(text), "retrieval_exchange": retrieval_exchange,
    }
    value, _ = _source(transcript, reference, child.get("_delegated_snapshot"))
    reference["source_sha256"] = hashlib.sha256(value.encode()).hexdigest()
    previous = child.get("_subagent_retained_evidence") or []
    retained = [
        item for item in previous if not (
            item["source_exchange"] == exchange and item["field"] == field
            and reference["start"] <= item["start"] and reference["end"] >= item["end"]
        )
    ]
    retained.append(reference)
    while len(retained) > 1:
        ranges = [_range(transcript, item, child.get("_delegated_snapshot")) for item in retained]
        if len(json.dumps(ranges, ensure_ascii=False)) <= _RETAINED_CHARS:
            break
        retained.pop(0)
    child["_subagent_retained_evidence"] = retained


def retained_evidence_context(child, transcript, *, before_exchange, max_chars=_RETAINED_CHARS):
    selected = []
    for reference in reversed(child.get("_subagent_retained_evidence") or []):
        if reference["retrieval_exchange"] >= before_exchange:
            continue  # The current tool response already carries this slice.
        item = _range(transcript, reference, child.get("_delegated_snapshot"))
        if item is None:
            continue
        candidate = [item, *selected]
        body = json.dumps({
            "notice": "Requested historical source ranges, not current-file or success authority. "
            "Use these retained ranges instead of fetching the same evidence again.",
            "ranges": candidate,
        }, ensure_ascii=False).replace("<", "\\u003c")
        if len(body) <= max_chars:
            selected = candidate
    if not selected:
        return []
    return [{"role": "assistant", "content": json.dumps({
        "notice": "Requested historical source ranges, not current-file or success authority. "
        "Use these retained ranges instead of fetching the same evidence again.",
        "ranges": selected,
    }, ensure_ascii=False).replace("<", "\\u003c")}]
