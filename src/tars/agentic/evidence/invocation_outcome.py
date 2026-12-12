"""Distinguish reported command failures from a successful transport process."""

from __future__ import annotations

import json
import re
from typing import Any

_TEXT_FAILURE = re.compile(r"^(ERROR:|BLOCKED:|TIMEOUT:|Exit code:\s*(-?\d+)\b)", re.I)
_ENVELOPE_FIELDS = ("stdout", "stderr", "output", "result", "results")


def reported_failure(output: str, *, receipt_only: bool = False) -> dict[str, Any] | None:
    """Inspect receipt envelopes, not arbitrary JSON data or quoted error mentions.

    This is a report from the invoked command, not its OS exit status. Keep the
    two separate: HTTP/SSH wrappers can exit zero even when their work failed.
    """
    def inspect(value: Any, depth: int) -> dict[str, Any] | None:
        if depth > 8:
            return None
        if isinstance(value, str):
            text = value.removeprefix("\x1eTARS_SHELL_RECEIPT\n").strip()
            match = _TEXT_FAILURE.match(text)
            if match:
                code = int(match.group(2)) if match.group(2) is not None else None
                if code != 0:
                    return {"state": "reported_failure", "code": code}
            try:
                parsed = json.loads(text)
            except (ValueError, RecursionError):
                return None
            if isinstance(parsed, (dict, list)):
                return inspect(parsed, depth + 1)
        elif isinstance(value, list):
            if receipt_only:
                return None
            for item in value:
                failure = inspect(item, depth + 1)
                if failure:
                    return failure
        elif isinstance(value, dict):
            # A retrieval receipt describes the lookup, not the older output it carries.
            if receipt_only:
                return {"state": "reported_failure", "code": None} if value.get("ok") is False else None
            for field in ("exit_code", "returncode", "return_code"):
                code = value.get(field)
                if type(code) is int and code != 0:
                    return {"state": "reported_failure", "code": code}
            status = value.get("exit_status")
            if isinstance(status, dict):
                code = status.get("code")
                if (type(code) is int and code != 0) or status.get("state") in (
                    "failed", "timed_out", "blocked",
                ):
                    return {
                        "state": "reported_failure", "code": code if type(code) is int else None,
                    }
            if value.get("status") in ("failed", "error", "blocked", "timed_out"):
                return {"state": "reported_failure", "code": None}
            for field in _ENVELOPE_FIELDS:
                failure = inspect(value.get(field), depth + 1)
                if failure:
                    return failure
        return None

    return inspect(output, 0)
