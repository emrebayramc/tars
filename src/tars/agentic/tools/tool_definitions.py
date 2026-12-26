"""Assemble the canonical tool list and select the tools exposed for a turn."""
from __future__ import annotations

from typing import Any

from tars.chat_csv_query import QUERY_CHAT_ATTACHMENT_DEFINITION
from tars.chat_text import READ_CHAT_ATTACHMENT_DEFINITION

from ..evidence.invocation_evidence_index import LIST_INVOCATION_EVIDENCE_DEFINITION
from ..objective.objective_constraint_tool import GET_OBJECTIVE_CONSTRAINT_DEFINITION
from ..objective.objective_evidence_tool import VERIFY_OBJECTIVE_EVIDENCE_DEFINITION
from ..objective.objective_runtime import OBSERVATION_TOOLS
from ..objective.objective_tool_contract import UPDATE_OBJECTIVE_TREE_DEFINITION
from ..objective.objective_work_tool import LIST_OBJECTIVE_WORK_DEFINITION
from ..pull_requests.pr_file_tool import GET_PULL_REQUEST_FILE_DEFINITION
from .session_messages import SESSION_MESSAGE_TOOL_DEFINITIONS, SESSION_MESSAGE_TOOLS
from .tool_definitions_session import SESSION_TOOL_DEFINITIONS
from .tool_definitions_workspace import WORKSPACE_TOOL_DEFINITIONS

# Assemble the canonical TOOL_DEFINITIONS list
TOOL_DEFINITIONS = [
    *WORKSPACE_TOOL_DEFINITIONS, *SESSION_TOOL_DEFINITIONS,
    GET_OBJECTIVE_CONSTRAINT_DEFINITION, UPDATE_OBJECTIVE_TREE_DEFINITION,
    VERIFY_OBJECTIVE_EVIDENCE_DEFINITION, LIST_OBJECTIVE_WORK_DEFINITION,
    LIST_INVOCATION_EVIDENCE_DEFINITION,
    GET_PULL_REQUEST_FILE_DEFINITION, READ_CHAT_ATTACHMENT_DEFINITION, QUERY_CHAT_ATTACHMENT_DEFINITION,
    *SESSION_MESSAGE_TOOL_DEFINITIONS,
]
_WEB_TOOL_NAMES = frozenset({"WebSearch", "WebFetch"})
_PROJECT_TOOL_NAMES = frozenset({"SaveRule", "SaveProjectContext", "GetUsageStats"})
_BROWSER_TOOL_NAMES = frozenset({
    "browser_connect",
    "browser_tabs",
    "browser_select_tab",
    "browser_navigate",
    "browser_click",
    "browser_type",
    "browser_scroll",
    "browser_snapshot",
    "browser_screenshot",
    "browser_console",
    "browser_network",
})
_MEDIA_TOOL_NAMES = frozenset(
    {"ViewImage", "GenerateImage", "GenerateVideo", "GenerateNarration", "GenerateSpeech"}
)


_MCP_TOOL_NAMES = frozenset({"MCPListTools", "MCPCallTool", "ManageMCPServers"})
_STABLE_OBSERVATION_TOOLS = (
    OBSERVATION_TOOLS | frozenset({"UpdateObjectiveTree"})
) - {"ListInvocationEvidence"}


def _sort_jsonish(obj: Any) -> Any:
    """Recursively sort dict keys for stable tool-schema serialization (prompt-cache task 2)."""
    if isinstance(obj, dict):
        return {k: _sort_jsonish(v) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        return [_sort_jsonish(x) for x in obj]
    return obj


def _tool_pack_rank(name: str) -> tuple[int, str]:
    """Keep observation schemas ahead of tools gated by the active objective."""
    if name in _WEB_TOOL_NAMES:
        return (3, name)
    if name in _PROJECT_TOOL_NAMES:
        return (4, name)
    if name in _BROWSER_TOOL_NAMES:
        return (5, name)
    if name in _MEDIA_TOOL_NAMES:
        return (6, name)
    if name in _MCP_TOOL_NAMES:
        return (7, name)
    if name in SESSION_MESSAGE_TOOLS:
        return (8, name)
    if name in _STABLE_OBSERVATION_TOOLS:
        return (0, name)
    if name == "ListInvocationEvidence":
        return (1, name)
    return (2, name)


def _tool_to_responses_entry(td: dict[str, Any]) -> dict[str, Any]:
    fn = td["function"]
    parameters = _sort_jsonish(fn["parameters"])
    if parameters.get("type") == "object":
        parameters = {
            **parameters,
            "properties": dict(parameters.get("properties") or {}),
            "additionalProperties": False,
        }
    return {
        "type": "function",
        "name": fn["name"],
        "description": fn["description"],
        # Responses may otherwise normalize optional fields into required arguments.
        "strict": fn.get("strict", False),
        "parameters": _sort_jsonish(parameters),
    }


TOOL_DEFINITIONS_RESPONSES = [
    _tool_to_responses_entry(td)
    for td in sorted(
        TOOL_DEFINITIONS, key=lambda t: _tool_pack_rank(str(t["function"]["name"]))
    )
]
