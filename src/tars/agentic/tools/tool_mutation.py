"""Shared classification for tools that can change external or workspace state."""

from __future__ import annotations

from typing import Any

from tars.agentic.workspace.shell_command_intent import is_inspection_command

FILE_MUTATING_TOOLS = frozenset(
    {
        "Write", "MultiFileBulkStrReplace", "Delete", "Shell",
        "CheckoutCommand", "GenerateImage", "browser_download",
    }
)

MUTATING_TOOLS = FILE_MUTATING_TOOLS | frozenset(
    {
        "NewPrDelivery", "PrReviewFixDelivery", "Task", "SaveRule",
        "SaveProjectContext", "MCPCallTool",
        "GenerateVideo", "GenerateNarration", "GenerateSpeech", "browser_click",
        "browser_type",
    }
)


def tool_can_mutate(tool_name: str, args: dict[str, Any] | None) -> bool:
    if tool_name == "AwaitShell":
        action = (args or {}).get("action")
        return (isinstance(action, dict) and action.get("kind") in {"release_workspace", "cancel"}
                or (args or {}).get("release_workspace") is True
                or (args or {}).get("cancel") is True)
    if tool_name == "Shell" and is_inspection_command(str((args or {}).get("command") or "")):
        return False
    if tool_name == "CheckoutCommand" and (args or {}).get("_checkout_read_only") is True:
        return False
    if tool_name in MUTATING_TOOLS:
        return True
    if tool_name == "ManageMCPServers":
        operation = str((args or {}).get("operation") or "list").strip().lower()
        return operation != "list"
    return False
