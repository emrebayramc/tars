"""Executor tool inventory for a remote turn; capability is not authorization."""
from __future__ import annotations

import json
from typing import Any

REMOTE_TOOLS_HEADER = "X-Tars-Remote-Tools"
REMOTE_EXECUTOR_TOOLS = frozenset({
    "CheckoutCommand", "GetPullRequestSnapshot", "GetPullRequestReviewHistory",
    "GetPullRequestFile", "Shell", "Read", "ViewImage", "Write", "Delete",
    "MultiFileBulkStrReplace", "Grep", "Glob", "FileOutline", "WebFetch",
    "WebSearch", "GenerateImage", "GenerateVideo", "GenerateNarration",
    "GenerateSpeech", "ReadLints", "MCPListTools", "MCPCallTool",
    "ManageMCPServers", "SemanticSearch", "browser_connect", "browser_tabs",
    "browser_select_tab", "browser_navigate", "browser_click", "browser_type",
    "browser_scroll", "browser_snapshot", "browser_screenshot",
    "browser_download", "browser_console", "browser_network",
})
LEGACY_REMOTE_TOOLS = frozenset({
    "Read", "FileOutline", "Glob", "Write", "Shell",
})


def parse_remote_tools(header: str | None) -> frozenset[str]:
    """Absent inventory grants only the portable legacy surface."""
    if header is None:
        return LEGACY_REMOTE_TOOLS
    if len(header) > 2048:
        raise ValueError("remote tool inventory is too large")
    try:
        payload = json.loads(header)
    except ValueError as exc:
        raise ValueError("invalid remote tool inventory") from exc
    if (
        not isinstance(payload, dict) or type(payload.get("version")) is not int
        or payload["version"] != 1
        or type(payload.get("tools")) is not list
    ):
        raise ValueError("remote tool inventory requires version 1 and a tools list")
    tools = payload["tools"]
    if (
        len(tools) > len(REMOTE_EXECUTOR_TOOLS)
        or any(type(name) is not str or name not in REMOTE_EXECUTOR_TOOLS for name in tools)
        or len(set(tools)) != len(tools)
    ):
        raise ValueError("remote tool inventory contains unsupported or duplicate names")
    return frozenset(tools)


def bind_remote_tools(state: dict[str, Any], header: str | None) -> None:
    tools = parse_remote_tools(header)
    state["_remote_executor_tools"] = sorted(tools)
    state["_remote_executor_tools_turn_uid"] = state.get("_current_turn_uid")


def remote_tools_for_state(state: dict[str, Any] | None) -> frozenset[str] | None:
    if not state or not (
        state.get("_remote_execution_required") or state.get("_tool_result_queue") is not None
    ):
        return None
    saved = state.get("_remote_executor_tools")
    if (
        state.get("_remote_executor_tools_turn_uid") == state.get("_current_turn_uid")
        and isinstance(saved, list)
        and all(type(name) is str and name in REMOTE_EXECUTOR_TOOLS for name in saved)
    ):
        return frozenset(saved)
    return LEGACY_REMOTE_TOOLS


def remote_checkout_available(state: dict[str, Any]) -> bool:
    from tars.execution_policy import policy_for_state

    supported = remote_tools_for_state(state)
    return not policy_for_state(state).configured and (
        supported is None or "CheckoutCommand" in supported
    )


def required_remote_tool(name: str, args: dict[str, Any] | None = None) -> str | None:
    if name in REMOTE_EXECUTOR_TOOLS:
        return name
    if name in {"SaveRule", "SaveProjectContext"}:
        return "Write"
    if name in {"NewPrDelivery", "PrReviewFixDelivery"}:
        return "CheckoutCommand"
    if name == "Task" and isinstance(args, dict):
        requested = str(args.get("subagent_type") or "").strip().lower()
        if requested in {"shell", "general", "best_of_n"} or args.get("base_ref"):
            return "CheckoutCommand"
    return None


def remote_tool_unavailable(
    state: dict[str, Any] | None, name: str, args: dict[str, Any] | None = None,
) -> str | None:
    supported = remote_tools_for_state(state)
    required = required_remote_tool(name, args)
    if required == "CheckoutCommand":
        from tars.execution_policy import policy_for_state

        if policy_for_state(state).configured:
            return "BLOCKED: internal checkout requires exact future-command approval; no operation executed."
    if supported is not None and required is not None and required not in supported:
        return f"BLOCKED: remote executor does not support {required}; no operation executed."
    return None
