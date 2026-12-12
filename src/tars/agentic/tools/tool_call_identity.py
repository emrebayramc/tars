"""Invocation identity, independent of whether two operations have equal arguments."""
from __future__ import annotations

import json


def unique_tool_calls(batch):
    seen = {}
    result = []
    for call_id, name, arguments in batch:
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("tool invocation requires a call ID")
        signature = (name, json.dumps(arguments, sort_keys=True, allow_nan=False))
        if call_id in seen:
            if seen[call_id] != signature:
                raise ValueError(f"tool call ID reused with different arguments: {call_id}")
            continue
        seen[call_id] = signature
        result.append((call_id, name, arguments))
    return result
