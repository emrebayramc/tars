from __future__ import annotations

import os
from typing import Any

TIMEOUT_CLASS_SECONDS: dict[str, int] = {
    "quick": 30,
    "normal": 60,
    "validation": 300,
    "long": 900,
}

_DEFAULT_MAX_TOOL_TIMEOUT_SECONDS = 3600


def _max_tool_timeout_seconds_from_env() -> int:
    raw = (os.environ.get("TARS_MAX_TOOL_TIMEOUT_SECONDS") or "").strip()
    if not raw:
        return _DEFAULT_MAX_TOOL_TIMEOUT_SECONDS
    try:
        parsed = int(raw)
    except ValueError:
        return _DEFAULT_MAX_TOOL_TIMEOUT_SECONDS
    return max(1, parsed)


MAX_TOOL_TIMEOUT_SECONDS = _max_tool_timeout_seconds_from_env()

TIMEOUT_SECONDS_PROPERTY = {
    "type": "integer",
    "minimum": 1,
    "maximum": MAX_TOOL_TIMEOUT_SECONDS,
    "description": "Optional timeout in seconds; overrides timeout_class when both are set.",
}

TIMEOUT_CLASS_PROPERTY = {
    "type": "string",
    "enum": list(TIMEOUT_CLASS_SECONDS),
    "description": "Timeout class used when timeout_seconds is absent.",
}

REMOTE_TOOL_DEFAULT_TIMEOUTS_S: dict[str, float] = {
    "GetPullRequestSnapshot": 120,
    "GetPullRequestFile": 120,
    "GetPullRequestReviewHistory": 120,
    "Shell": 300,
    "Read": 60,
    "FileOutline": 45,
    "Grep": 60,
    "Glob": 45,
    "WebFetch": 60,
    "browser_connect": 60,
    "browser_tabs": 30,
    "browser_select_tab": 30,
    "browser_navigate": 60,
    "browser_click": 60,
    "browser_type": 60,
    "browser_scroll": 30,
    "browser_snapshot": 30,
    "browser_screenshot": 30,
    "browser_download": 60,
    "browser_console": 30,
    "browser_network": 30,
    "ReadLints": 300,
    "MCPListTools": 60,
    "MCPCallTool": 180,
    "ManageMCPServers": 60,
    "GenerateVideo": 900,
    "GenerateNarration": 180,
    "GenerateSpeech": 180,
    "MultiFileBulkStrReplace": 60,
    "Write": 60,
    "Delete": 30,
}


def timeout_seconds_for_args(fn_name: str, fn_args: dict[str, Any]) -> float:
    timeout_class = fn_args.get("timeout_class")
    if isinstance(timeout_class, str):
        seconds = TIMEOUT_CLASS_SECONDS.get(timeout_class.strip().lower())
        if seconds is not None:
            baseline = float(seconds)
        else:
            baseline = float(REMOTE_TOOL_DEFAULT_TIMEOUTS_S.get(fn_name, 60))
    else:
        baseline = float(REMOTE_TOOL_DEFAULT_TIMEOUTS_S.get(fn_name, 60))

    raw_timeout = fn_args.get("timeout_seconds")
    if isinstance(raw_timeout, bool):
        raw_timeout = None
    if isinstance(raw_timeout, int) and len(str(abs(raw_timeout))) <= 18 and raw_timeout > 0:
        return float(min(raw_timeout, MAX_TOOL_TIMEOUT_SECONDS))
    if (
        isinstance(raw_timeout, str)
        and len(raw_timeout.strip()) <= 18
        and raw_timeout.strip().isdigit()
    ):
        return float(min(int(raw_timeout.strip()), MAX_TOOL_TIMEOUT_SECONDS))
    return baseline


_REMOTE_TOOL_RESULTS_MIN_BATCH_DEADLINE_S = 90.0
_REMOTE_TOOL_RECEIPT_DEADLINE_S = 45.0
_REMOTE_TOOL_RESULTS_GRACE_S = 45.0


def remote_tool_receipt_deadline_s(*, results_deadline_s: float) -> float:
    """Bound how long dispatch may remain unacknowledged by any IDE executor."""
    override = (os.environ.get("TARS_REMOTE_TOOL_RECEIPT_DEADLINE_S") or "").strip()
    configured = (
        float(int(override))
        if override.isdigit() and int(override) > 0
        else _REMOTE_TOOL_RECEIPT_DEADLINE_S
    )
    return min(configured, results_deadline_s)


def remote_tool_results_deadline_s(
    batch: list[tuple[str, str, dict[str, Any]]] | None = None,
) -> float:
    override = (os.environ.get("TARS_REMOTE_TOOL_RESULTS_DEADLINE_S") or "").strip()
    if override.isdigit() and int(override) > 0:
        return float(int(override))
    if batch:
        tool_deadline = (
            max(timeout_seconds_for_args(fn_name, fn_args) for _, fn_name, fn_args in batch)
            + _REMOTE_TOOL_RESULTS_GRACE_S
        )
        return max(_REMOTE_TOOL_RESULTS_MIN_BATCH_DEADLINE_S, tool_deadline)
    return 60.0
