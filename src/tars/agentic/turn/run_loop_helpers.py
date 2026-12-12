from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from tars.agentic.terminal.terminal_rendering import format_terminal_response, terminal_action_offer
from tars.agentic.terminal.terminal_schema import (
    TERMINAL_RESPONSE_JSON_SCHEMA,
    TERMINAL_RESPONSE_SCHEMA_NAME,
    terminal_response_text_format,
)

__all__ = [
    "TERMINAL_RESPONSE_SCHEMA_NAME", "TERMINAL_RESPONSE_JSON_SCHEMA",
    "terminal_response_text_format", "format_terminal_response", "terminal_action_offer",
    "extract_response_text", "extract_reasoning_text", "extract_function_calls",
    "response_message_records", "response_function_call_records", "response_refusal_text",
]


def _decode_single_json_value(text: str) -> Any | None:
    decoder = json.JSONDecoder()
    try:
        value, index = decoder.raw_decode(text)
    except json.JSONDecodeError:
        return None
    if text[index:].strip():
        return None
    return value


def _canonical_terminal_response_json(parts: list[str]) -> str | None:
    values: list[dict[str, Any]] = []
    for part in parts:
        text = part.strip()
        if not text:
            continue
        value = _decode_single_json_value(text)
        if not isinstance(value, dict) or "answer" not in value:
            return None
        values.append(value)
    if not values:
        return None
    return json.dumps(values[-1], ensure_ascii=False)


def _field(value, name):
    return value.get(name) if isinstance(value, dict) else getattr(value, name, None)


def response_message_records(output: list[Any]) -> list[dict[str, Any]]:
    messages = []
    for item in output:
        if _field(item, "type") != "message":
            continue
        content = []
        for part in _field(item, "content") or []:
            kind = _field(part, "type")
            key = "text" if kind == "output_text" else "refusal" if kind == "refusal" else None
            if key is not None:
                content.append({"type": kind, key: _field(part, key) or ""})
        messages.append({
            **{key: _field(item, key) for key in ("id", "role", "status", "phase")},
            "content": content,
        })
    return messages


def response_function_call_records(output: list[Any]) -> list[dict[str, Any]]:
    return [
        {key: _field(item, key) for key in (
            "id", "call_id", "name", "arguments", "status",
        )}
        for item in output if _field(item, "type") == "function_call"
    ]


def response_refusal_text(output: list[Any]) -> str:
    return "\n".join(
        part["refusal"] for message in response_message_records(output)
        for part in message["content"] if part["type"] == "refusal"
    )


def extract_response_text(
    output: list[Any], *, on_commentary: Callable[[str | None, str], None] | None = None,
    unphased_commentary: bool = False,
) -> str:
    messages = response_message_records(output)
    texts = [
        "".join(part.get("text", part.get("refusal", "")) for part in message["content"])
        for message in messages
    ]
    finals = [index for index, message in enumerate(messages)
              if message["phase"] == "final_answer"]
    selected = finals[-1] if finals else None
    if selected is None and texts and messages[-1]["phase"] != "commentary":
        value = _decode_single_json_value(texts[-1].strip())
        if isinstance(value, dict) and "answer" in value and "status" in value:
            # Older providers omit phase. A complete final protocol message is
            # still distinct from preceding messages, not a substring to salvage.
            selected = len(texts) - 1
    if selected is not None:
        if on_commentary is not None:
            for index, text in enumerate(texts):
                if index != selected and text.strip():
                    on_commentary(messages[index]["id"], text)
        return texts[selected]
    if on_commentary is not None:
        for message, text in zip(messages, texts):
            if (message["phase"] == "commentary"
                    or (unphased_commentary and message["phase"] is None)) and text.strip():
                on_commentary(message["id"], text)
    parts = [
        part.get("text", part.get("refusal", ""))
        for message in messages for part in message["content"]
    ]
    return _canonical_terminal_response_json(parts) or "\n".join(parts)


def extract_reasoning_text(output: list[Any]) -> str:
    parts: list[str] = []
    for item in output:
        item_type = getattr(item, "type", None) or (
            item.get("type") if isinstance(item, dict) else None
        )
        if item_type != "reasoning":
            continue
        summary = getattr(item, "summary", None) or (
            item.get("summary", []) if isinstance(item, dict) else []
        )
        for sp in summary:
            sp_type = getattr(sp, "type", None) or (
                sp.get("type") if isinstance(sp, dict) else None
            )
            if sp_type != "summary_text":
                continue
            text = getattr(sp, "text", None) or (
                sp.get("text", "") if isinstance(sp, dict) else ""
            )
            if text.strip():
                parts.append(text.strip())
    return "\n".join(parts)


def extract_function_calls(output: list[Any]) -> list[Any]:
    calls: list[Any] = []
    for item in output:
        item_type = getattr(item, "type", None) or (
            item.get("type") if isinstance(item, dict) else None
        )
        if item_type == "function_call":
            calls.append(item)
    return calls
