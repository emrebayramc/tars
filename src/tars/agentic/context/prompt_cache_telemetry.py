"""Bounded, structural prompt-prefix churn telemetry."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from tars.runtime_context import turn_scratch

_PREFIX_SESSION = "[Session context"
_PREFIX_LEDGER = "[ACTIONS ALREADY EXECUTED"
_PREFIX_PRIOR_TOOLS = "[Key facts from that turn's tool executions"
_PREFIX_TIMEOUT = "[IMPORTANT — Work already done"
_PREFIX_CONTEXT_DEDUP = "[TARS_CONTEXT_DEDUP —"
_PREFIX_TOOL_MANIFEST = "[TOOL RESULT MANIFEST"


def _serialize(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, OverflowError):
        return str(value)


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "input_text"
        )
    return ""


def _input_bucket(item: dict[str, Any]) -> str:
    item_type = item.get("type")
    if item_type in {"function_call", "function_call_output"}:
        return "tool_replay"
    if item.get("role") == "developer" and _message_text(item.get("content")).startswith(
        "\n<objective_tree "
    ):
        return "objective_tree"
    if item.get("role") not in {"user", "assistant"}:
        return "unknown"
    text = _message_text(item.get("content"))
    if text.startswith(_PREFIX_SESSION):
        return "session_summary"
    if text.startswith(_PREFIX_LEDGER):
        return "action_ledger"
    if text.startswith(_PREFIX_PRIOR_TOOLS):
        return "prior_turn_tools"
    if text.startswith(_PREFIX_CONTEXT_DEDUP):
        return "dedup_pointer"
    if text.startswith(_PREFIX_TOOL_MANIFEST):
        return "tool_manifest"
    if text.startswith(_PREFIX_TIMEOUT):
        return "timeout_evidence"
    return "chat_user" if item.get("role") == "user" else "chat_assistant"


def _segments(
    instructions: str,
    input_items: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    instruction_segments: list[tuple[str, str]] | None = None,
) -> list[tuple[str, int, str]]:
    if (
        instruction_segments
        and "".join(payload for _, payload in instruction_segments) == instructions
    ):
        raw_segments = list(instruction_segments)
    else:
        raw_segments = [("instructions", _serialize(instructions or ""))]
    raw_segments.append(("tool_schema", _serialize(tools or [])))
    raw_segments.extend(
        (_input_bucket(item), _serialize(item))
        for item in input_items
        if isinstance(item, dict)
    )
    return [
        (bucket, len(payload), hashlib.sha256(payload.encode("utf-8")).hexdigest())
        for bucket, payload in raw_segments
    ]


def cache_prefix_telemetry(
    state: dict[str, Any],
    *,
    model: str,
    instructions: str,
    input_items: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    instruction_segments: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Compare this canonical prompt shape with the previous same-model call.

    The metric is structural: it never persists prompt text or fingerprints, only
    low-cardinality bucket labels and prefix lengths. Provider cache matching is
    opaque, so this explains likely prompt churn rather than claiming a cache hit.
    """
    current = _segments(
        instructions, input_items, tools, instruction_segments=instruction_segments
    )
    previous_by_model = turn_scratch(state).setdefault("_prompt_cache_prefix_by_model", {})
    previous = previous_by_model.get(model)
    total_chars = sum(chars for _, chars, _ in current)
    stable_chars = 0
    first_changed_bucket = "turn_start"
    prior_available = isinstance(previous, list)
    if prior_available:
        for index, (bucket, chars, digest) in enumerate(current):
            if index >= len(previous):
                first_changed_bucket = bucket
                break
            prior_bucket, _, prior_digest = previous[index]
            if bucket != prior_bucket or digest != prior_digest:
                first_changed_bucket = bucket
                break
            stable_chars += chars
        else:
            if len(previous) == len(current):
                first_changed_bucket = "unchanged"
            else:
                first_changed_bucket = previous[len(current)][0]
    previous_by_model[model] = current
    return {
        "previous_prompt_available": prior_available,
        "first_changed_bucket": first_changed_bucket,
        "stable_prefix_chars": stable_chars,
        "total_prompt_chars": total_chars,
        "stable_prefix_pct": 0 if total_chars == 0 else int(100 * stable_chars / total_chars),
    }
