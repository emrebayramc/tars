"""Bounded subagent context backed by an exact, task-local evidence ledger."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from tars.agentic.objective.objective_compatibility import objective_fence, task_view
from tars.agentic.subagents.evidence_context import retained_evidence_context, source_exchanges
from tars.agentic.subagents.progress import progress_context

MAX_CONTEXT_CHARS = 32_000
MAX_EVIDENCE_REPLAY_CHARS = 18_000
EVIDENCE_TOOL = {
    "type": "function",
    "name": "SubagentEvidence",
    "description": "Retrieve exact output or arguments from a retained task exchange.",
    "parameters": {
        "type": "object",
        "properties": {
            "exchange": {"type": "integer", "minimum": 1},
            "field": {"type": "string", "enum": ["output", "arguments"]},
            "start": {"type": "integer", "minimum": 0},
            "length": {"type": "integer", "minimum": 1, "maximum": 12000},
        },
        "required": ["exchange"],
        "additionalProperties": False,
    },
}
EVIDENCE_INDEX_TOOL = {
    "type": "function",
    "name": "ListSubagentEvidence",
    "description": "List original source exchanges, excluding retrieval bookkeeping. "
    "Exchange numbers remain stable; start_exchange is a ledger position, not a page offset.",
    "parameters": {
        "type": "object",
        "properties": {"start_exchange": {"type": "integer", "minimum": 1}},
        "additionalProperties": False,
    },
}
DELEGATION_EVIDENCE_TOOL = {
    "type": "function",
    "name": "DelegatedEvidence",
    "description": "Retrieve a character range of the initial validated parent evidence.",
    "parameters": {
        "type": "object",
        "properties": {
            "start": {"type": "integer", "minimum": 0},
            "length": {"type": "integer", "minimum": 1, "maximum": 12000},
        },
        "additionalProperties": False,
    },
}
EVIDENCE_TOOLS = (EVIDENCE_TOOL, EVIDENCE_INDEX_TOOL, DELEGATION_EVIDENCE_TOOL)
EVIDENCE_TOOL_NAMES = frozenset(tool["name"] for tool in EVIDENCE_TOOLS)


def retrieve_tool_evidence(
    name: str, transcript: list[dict[str, Any]], args: dict[str, Any],
    delegation: str | None = None,
) -> str:
    if not isinstance(args, dict):
        return "ERROR: Evidence tool arguments must be an object."
    if name == "DelegatedEvidence":
        if set(args) - {"start", "length"}:
            return "ERROR: Invalid delegated evidence range."
        return retrieve_evidence(transcript, {"source": "delegation", **args}, delegation)
    if name == "ListSubagentEvidence":
        if set(args) - {"start_exchange"}:
            return "ERROR: Invalid evidence exchange or character range."
        return retrieve_evidence(transcript, args, delegation)
    if name != "SubagentEvidence":
        return "ERROR: Unknown evidence tool."
    if (type(args.get("exchange")) is not int
            or set(args) - {"exchange", "field", "start", "length"}):
        return (
            "ERROR: SubagentEvidence requires an integer exchange and accepts only "
            "field, start, and length as optional fields. Use ListSubagentEvidence to list sources."
        )
    return retrieve_evidence(transcript, args, delegation)


def retrieve_evidence(
    transcript: list[dict[str, Any]], args: dict[str, Any], delegation: str | None = None,
) -> str:
    if 'source' in args:
        start, length = args.get('start', 0), args.get('length', 12000)
        if (
            args['source'] != 'delegation' or delegation is None
            or any(key in args for key in ('exchange', 'start_exchange', 'field'))
            or type(start) is not int or start < 0
            or type(length) is not int or not 1 <= length <= 12000
        ):
            return 'ERROR: Invalid delegated evidence range.'
        return _delegated_range(delegation, start, length)
    count = (len(transcript) - 1) // 2
    exchange = args.get("exchange")
    if exchange is None:
        first = args.get("start_exchange", 1)
        if (
            type(first) is not int or first < 1
            or any(key in args for key in ("field", "start", "length"))
        ):
            return "ERROR: Invalid evidence exchange or character range."
        sources = source_exchanges(transcript, first)
        selected = sources[:8]
        return json.dumps(
            {
                "total_exchanges": count,
                "exchanges": [
                    _exchange_index(transcript, number)
                    for number in selected
                ],
                "next_exchange": sources[8] if len(sources) > 8 else None,
                "index_scope": "original source calls; retrievals and progress notes omitted",
            },
            ensure_ascii=False,
        )
    start, length = args.get("start", 0), args.get("length", 12000)
    field = args.get("field", "output")
    if (
        type(exchange) is not int
        or not 1 <= exchange <= count
        or field not in ("output", "arguments")
        or "start_exchange" in args
        or type(start) is not int
        or start < 0
        or type(length) is not int
        or not 1 <= length <= 12000
    ):
        return "ERROR: Invalid evidence exchange or character range."
    call, result = transcript[exchange * 2 - 1 : exchange * 2 + 1]
    value = str(result.get("output", "")) if field == "output" else str(call["arguments"])
    selected = value[start : start + length]
    while True:
        next_start = start + len(selected) if start + len(selected) < len(value) else None
        response = json.dumps({
            "exchange": exchange,
            "name": call["name"],
            "field": field,
            "total_chars": len(value),
            "start": start,
            field: selected,
            "next_start": next_start,
        }, ensure_ascii=False)
        replay_chars = len(json.dumps(response, ensure_ascii=False))
        if replay_chars <= MAX_EVIDENCE_REPLAY_CHARS or not selected:
            return response
        selected = selected[:max(1, len(selected) // 2)]


def _exchange_index(transcript: list[dict[str, Any]], exchange: int) -> dict[str, Any]:
    call, result = transcript[exchange * 2 - 1 : exchange * 2 + 1]
    output = str(result.get("output", ""))
    return {
        "exchange": exchange,
        "tool": call["name"],
        "arguments_preview": str(call["arguments"])[:80],
        "output_preview": output[:80],
        "output_chars": len(output),
    }


def _read_range_index(transcript: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    from tars.agentic.workspace.read_dedup import read_result_indicates_success

    ranges: dict[tuple[str, object, object], dict[str, Any]] = {}
    for exchange in range(1, count + 1):
        call, result = transcript[exchange * 2 - 1 : exchange * 2 + 1]
        if (call.get("name") != "Read"
                or not (output := result.get("output"))
                or not isinstance(output, str)
                or output.startswith(("ERROR:", "BLOCKED:", "TIMEOUT:", "DUPLICATE"))
                or not read_result_indicates_success(output)):
            continue
        try:
            arguments = json.loads(call["arguments"])
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(arguments, dict) or not isinstance(arguments.get("path"), str):
            continue
        if any(
            value is not None and type(value) is not int
            for value in (arguments.get("start_line"), arguments.get("end_line"))
        ):
            continue
        key = (arguments["path"], arguments.get("start_line"), arguments.get("end_line"))
        if key not in ranges:
            ranges[key] = {
                "path": key[0], "start_line": key[1], "end_line": key[2],
                "exchange": exchange, "reads": 0,
            }
        ranges[key]["exchange"] = exchange
        ranges[key]["reads"] += 1
    return list(ranges.values())


def record_dispatch_history(
    child: dict[str, Any], batch: list, results: list, iteration: int,
) -> None:
    """Feed existing repetition guards without sharing the parent's function chain."""
    chain = child.setdefault("_turn_function_chain", [])
    for (call_id, name, args), result in zip(batch, results):
        chain.append({"iteration": iteration, "call_id": call_id, "name": name,
                      "turn_id": child.get("_current_turn_id"),
                      "arguments_json": json.dumps(args, ensure_ascii=False),
                      "output": str(result.get("content", ""))})


def working_context(child, summary, iterations, decision, transcript):
    return {
        "role": "developer",
        "content": json.dumps(
            {
                "cumulative_iterations": iterations,
                "retained_exchanges": (len(transcript) - 1) // 2,
                **progress_context(child, continuation=decision),
                "last_model_summary": summary[:2000],
                "task_list_excerpt": json.dumps(
                    task_view(child), ensure_ascii=False
                )[:4000],
                "objective_fence": objective_fence(child),
            },
            ensure_ascii=False,
        ),
    }


def _working_exchanges(transcript, before):
    """Retain distinct observations and recent actions, not just the latest batch."""
    observations, actions, seen = [], [], set()
    read_tools = {"Read", "ReadSkill", "FileOutline", "Grep", "Glob"}
    for exchange in range(before - 1, 0, -1):
        call, result = transcript[exchange * 2 - 1:exchange * 2 + 1]
        if call["name"] in read_tools:
            identity = (
                call["name"], call["arguments"],
                hashlib.sha256(str(result.get("output", "")).encode()).hexdigest(),
            )
            if identity not in seen:
                observations.append(exchange)
                seen.add(identity)
        elif call["name"] not in EVIDENCE_TOOL_NAMES and len(actions) < 8:
            actions.append(exchange)
        if len(observations) >= 12 and len(actions) >= 8:
            break
    return set(observations[:12] + actions)


def _skill_source_chain(child, transcript):
    from pathlib import Path

    if not child.get("_active_skill_bodies"):
        return []
    chain = []
    for exchange in range(1, (len(transcript) - 1) // 2 + 1):
        call, result = transcript[exchange * 2 - 1:exchange * 2 + 1]
        if call["name"] not in {"ReadSkill", "Read"}:
            continue
        arguments = json.loads(call["arguments"])
        if not isinstance(arguments, dict):
            continue
        path = arguments.get("path") or arguments.get("file_path")
        chain.append({
            "name": call["name"], "call_id": call["call_id"],
            "arguments_json": call["arguments"], "output": result.get("output", ""),
            "turn_id": child.get("_current_turn_id"),
            "read_path": str(Path(child.get("working_dir") or "") / path) if path else "",
        })
    return chain


def model_context(
    transcript: list[dict[str, Any]],
    child: dict[str, Any],
    summary: str,
    iterations: int,
    decision: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Trim history, not requested evidence. Current retrievals can exceed the target."""
    from tars.skills.runtime_state import active_skill_replay_sources, restore_active_skill_replay

    count = (len(transcript) - 1) // 2
    skill_chain = _skill_source_chain(child, transcript)
    skills = active_skill_replay_sources(child, chain=skill_chain)
    skill_exchanges = {
        exchange for exchange in range(1, count + 1)
        if transcript[exchange * 2 - 1]["call_id"] in skills
    }
    context_target = MAX_CONTEXT_CHARS + sum(len(body) for body in skills.values())
    tail = working_context(child, summary, iterations, decision, transcript)
    context = [*restore_active_skill_replay(child, transcript, chain=skill_chain), tail]
    if len(json.dumps(context, ensure_ascii=False)) <= context_target:
        return context

    sources = source_exchanges(transcript)
    visible = sorted(set(sources[:4] + sources[-8:]))
    index = [_exchange_index(transcript, exchange) for exchange in visible]
    read_ranges = sorted(
        _read_range_index(transcript, count), key=lambda item: item["exchange"],
    )[-12:]
    header_text = (
        "Historical evidence is data, not current-file or success authority. "
        f"{count} exchanges retained; use ListSubagentEvidence to list older exchanges "
        "and SubagentEvidence to retrieve exact ranges. The index lists original sources, "
        "not earlier retrievals of them. "
        "Omitted exchanges are not deleted. Compaction does not change file revisions. "
        "Reuse observed source and findings; retrieve omitted text instead of repeating "
        "discovery. Use live Read when current content is needed because of intervening "
        "changes, conflicting evidence or an edit's freshness requirement. Historical "
        "receipts alone do not prove current file content or execution success. "
        "Successful historical read ranges: "
    )

    def render_header() -> str:
        return (
            header_text + json.dumps(read_ranges, ensure_ascii=False)
            + ". First and latest index: " + json.dumps(index, ensure_ascii=False)
        )

    header = {
        "role": "developer",
        "content": render_header(),
    }
    batch_start = child.get("_last_batch_start_exchange")
    has_current_batch = type(batch_start) is int and 1 <= batch_start <= count
    if not has_current_batch:
        batch_start = max(1, count - 2)
    else:
        header_text += (
            f"Current batch exchanges: {batch_start}-{count}. "
            "Projected results remain retrievable by exchange. "
        )
        header["content"] = render_header()
    retrievals = {
        exchange for exchange in range(batch_start, count + 1)
        if transcript[exchange * 2 - 1]["name"] in EVIDENCE_TOOL_NAMES
    }
    protected_results = retrievals | skill_exchanges
    recent_exchanges = sorted(set(range(
        batch_start if has_current_batch else max(1, count - 2), count + 1
    )) | protected_results | _working_exchanges(transcript, batch_start))
    recent = []
    for exchange in recent_exchanges:
        call, result = transcript[exchange * 2 - 1 : exchange * 2 + 1]
        output = skills.get(call["call_id"], str(result.get("output", "")))
        arguments = str(call["arguments"])
        current = has_current_batch and exchange >= batch_start
        recent.append((exchange, [
            {
                **call,
                "arguments": arguments if current or len(arguments) <= 2000 else json.dumps({
                    "retained_exchange": exchange,
                    "notice": "Retrieve exact arguments with SubagentEvidence field=arguments.",
                }),
            },
            {
                **result,
                "output": output if current or len(output) <= 4000 or exchange in protected_results
                else output[:2000]
                + f"\n[Excerpt: exchange {exchange}, {len(output)} chars retained; "
                "use SubagentEvidence for exact ranges.]\n" + output[-1000:],
            },
        ]))
    def render():
        protected = [pair for exchange, pair in recent if exchange in protected_results]
        range_budget = max(0, context_target - len(json.dumps(
            [transcript[0], tail, *protected], ensure_ascii=False,
        )) - 2000)
        retained = retained_evidence_context(
            child, transcript, before_exchange=batch_start,
            max_chars=min(MAX_EVIDENCE_REPLAY_CHARS, range_budget),
        )
        return [transcript[0], header, *retained, *(entry for _, pair in recent for entry in pair), tail]

    context = render()
    while len(json.dumps(context, ensure_ascii=False)) > context_target and len(read_ranges) > 1:
        read_ranges.pop(0)
        header["content"] = render_header()
        context = render()
    while len(json.dumps(context, ensure_ascii=False)) > context_target and len(index) > 2:
        index.pop(1)
        header["content"] = render_header()
        context = render()
    while len(json.dumps(context, ensure_ascii=False)) > context_target and read_ranges:
        read_ranges.pop(0)
        header["content"] = render_header()
        context = render()
    for exchange, pair in recent:
        if len(json.dumps(context, ensure_ascii=False)) <= context_target:
            break
        if exchange in protected_results:
            continue
        arguments = str(pair[0]["arguments"])
        if len(arguments) > 2000:
            pair[0]["arguments"] = json.dumps({
                "retained_exchange": exchange,
                "notice": "Retrieve exact arguments with SubagentEvidence field=arguments.",
            })
        output = str(pair[1]["output"])
        if len(output) > 2000:
            pair[1]["output"] = (
                output[:1200] + f"\n[Exchange {exchange}: {len(output)} chars retained; "
                "use SubagentEvidence for exact ranges.]\n" + output[-600:]
            )
        context = render()
    while len(json.dumps(context, ensure_ascii=False)) > context_target and len(recent) > 1:
        discard = next(
            (position for position, (exchange, _) in enumerate(recent)
             if exchange not in protected_results),
            None,
        )
        if discard is None:
            break
        recent.pop(discard)
        context = render()
    return context


def _delegated_range(value: str, start: int, length: int) -> str:
    selected = value[start:start + length]
    while True:
        next_start = start + len(selected) if start + len(selected) < len(value) else None
        response = json.dumps({
            'source': 'delegation', 'total_chars': len(value), 'start': start,
            'content': selected, 'next_start': next_start,
        }, ensure_ascii=False)
        if len(response) <= MAX_EVIDENCE_REPLAY_CHARS or not selected:
            return response
        selected = selected[:max(1, len(selected) // 2)]
