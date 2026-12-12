"""Bounded structural projections for oversized JSON tool results."""

from __future__ import annotations

import json
from itertools import islice
from typing import Any

_PRIORITY = {"status", "error", "errors", "exit_code", "returncode", "id", "job_id", "count"}


def _describe(value: Any, depth: int, fields: int) -> Any:
    if isinstance(value, str):
        return value if len(value) <= 160 else value[:160] + "…"
    if isinstance(value, list):
        result: dict[str, Any] = {"type": "array", "count": len(value)}
        if value and depth > 0:
            result["first_item_sample"] = _describe(value[0], depth - 1, fields)
        return result
    if isinstance(value, dict):
        result = {"type": "object", "key_count": len(value)}
        if depth > 0:
            keys = list(islice((key for key in value if key in _PRIORITY), fields))
            keys += list(islice((key for key in value if key not in _PRIORITY), fields - len(keys)))
            result["fields"] = {
                key: _describe(value[key], depth - 1, fields)
                for key in keys if len(key) <= 160
            }
            result["omitted_field_count"] = len(value) - len(result["fields"])
        return result
    return value


def oversized_json_projection(result: str, max_chars: int = 8000) -> str | None:
    """Retain structure, not a misleading fragment of minified JSON.

    Projections are deliberately incomplete; callers must retain the raw artifact.
    Array samples do not establish success or summarize all rows.
    """
    try:
        value = json.loads(result)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, (dict, list)):
        return None
    for fields in (16, 8, 4, 0):
        projection = json.dumps(
            _describe(value, 2, fields), ensure_ascii=False, separators=(",", ":"),
        )
        if len(projection) <= min(8000, max_chars):
            return projection
    return None
