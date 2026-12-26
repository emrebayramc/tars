from __future__ import annotations

import json
import logging
import os
from copy import deepcopy
from typing import Any

from tars.agentic.integrations.video_tool_definitions import media_tool_configured
from tars.agentic.objective.objective_runtime import (
    REVIEW_OBSERVATION_TOOLS,
    observation_tools_for_state,
)
from tars.agentic.tools.session_messages import SESSION_MESSAGE_TOOLS
from tars.agentic.tools.tool_definitions import TOOL_DEFINITIONS_RESPONSES
from tars.remote_execution_capabilities import remote_checkout_available, remote_tools_for_state, required_remote_tool
from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")

_TOOL_DEFINITIONS_RESPONSES_REMOTE = list(TOOL_DEFINITIONS_RESPONSES)
_WEB_TOOLS = frozenset({"WebSearch", "WebFetch"})
_PROJECT_TOOLS = frozenset({"SaveRule", "SaveProjectContext", "GetUsageStats", "NewPrDelivery"})
_BROWSER_TOOLS = frozenset({
    "browser_connect",
    "browser_tabs",
    "browser_select_tab",
    "browser_navigate",
    "browser_click",
    "browser_type",
    "browser_scroll",
    "browser_snapshot",
    "browser_screenshot",
    "browser_download",
    "browser_console",
    "browser_network",
})
_MEDIA_TOOLS = frozenset({"ViewImage", "GenerateImage", "GenerateVideo", "GenerateNarration", "GenerateSpeech"})
_MCP_TOOLS = frozenset({"MCPListTools", "MCPCallTool", "ManageMCPServers"})
_EDITING_TOOLS = frozenset({"Write", "Delete", "MultiFileBulkStrReplace", "PrReviewFixDelivery"})
_PLANNING_TOOLS = frozenset({"VerifyObjectiveEvidence"})
_OPTIONAL_SCHEMA_TOOLS = (
    _WEB_TOOLS | _PROJECT_TOOLS | _BROWSER_TOOLS | _MEDIA_TOOLS | _MCP_TOOLS
    | _EDITING_TOOLS | _PLANNING_TOOLS | SESSION_MESSAGE_TOOLS
)
_REVIEW_SCHEMA_TOOLS = REVIEW_OBSERVATION_TOOLS
_TOOL_PACK_CATALOG = {
    "editing": "File creation, exact multi-file edits, deletion, and PR-fix delivery.",
    "planning": "Full Objective Tree planning and acceptance verification controls.",
    "web": "Public web research: search for sources and fetch specific documentation pages.",
    "project": (
        "Durable project guidance and PR delivery/accounting: save rules/context, deliver a "
        "new PR with linked task reconciliation, or read usage for a PR footer."
    ),
    "browser": (
        "Browser UI (local headless Chromium/Chrome or opted-in Chrome/CDP): "
        "navigate, click, type, scroll, snapshot, visual screenshot, "
        "download observed resources, console, and network inspection."
    ),
    "media": (
        "Inspect local images visually; generate GPT Image stills, Sora video, and Azure audio."
    ),
    "mcp": (
        "External MCP servers: list, configure, and call workspace-provided "
        "MCP tools such as Figma or ClickHouse."
    ),
    "sessions": "Find the user's other TARS sessions in any project and message them.",
}


def _tool_schema_profile_for_state(state: dict[str, Any]) -> str:
    requested = str(os.environ.get("TARS_TOOL_SCHEMA_PROFILE") or "auto").strip().lower()
    if requested in {"full", "core"}:
        return requested
    return "auto"


def _requested_tool_packs(state: dict[str, Any]) -> list[str]:
    raw = turn_scratch(state).get("_requested_tool_packs") or []
    if isinstance(raw, set):
        values = sorted(raw, key=lambda value: str(value))
    elif isinstance(raw, (list, tuple)):
        values = raw
    else:
        values = []
    requested: list[str] = []
    for value in values:
        pack = str(value).strip().lower()
        if pack in _TOOL_PACK_CATALOG and pack not in requested:
            requested.append(pack)
    return requested


_TOOL_PACK_TELEMETRY_LIMIT = 120


def _tool_pack_turn_record(state: dict[str, Any]) -> dict[str, Any] | None:
    turn_id = state.get("_current_turn_id")
    if not isinstance(turn_id, int):
        return None
    by_turn = state.setdefault("_tool_pack_hydration_by_turn", {})
    if not isinstance(by_turn, dict):
        return None
    record = by_turn.setdefault(
        str(turn_id),
        {
            "prehydrated_packs": [],
            "used_prehydrated_packs": [],
            "skipped_unused_packs": [],
            "observed_direct_prehydrated_tool_calls": 0,
            "avoided_model_rounds": 0,
            "request_tool_pack_calls": 0,
            "fallback_request_tool_pack_calls": 0,
            "used_packs": [],
            "reused_continuation_packs": [],
        },
    )
    view = state.get("_objective_compatibility")
    root_id = view.get("focused_root_id") if isinstance(view, dict) else None
    if isinstance(root_id, str) and root_id and not record.get("root_id"):
        record["root_id"] = root_id
    while len(by_turn) > _TOOL_PACK_TELEMETRY_LIMIT:
        by_turn.pop(next(iter(by_turn)))
    return record


def _append_packs(record: dict[str, Any], key: str, packs: list[str]) -> None:
    values = record.setdefault(key, [])
    if not isinstance(values, list):
        values = []
        record[key] = values
    for pack in packs:
        if pack not in values:
            values.append(pack)


def _prehydrate_continuation_tool_packs(
    state: dict[str, Any], user_text: str,
) -> list[str]:
    """Carry packs from the preceding turn for retained or selected continuation work.

    An explicit grant survives a cancelled turn even when the model never got
    to call the pack's tools; reused packs keep it alive across cancels.
    """
    if _tool_schema_profile_for_state(state) != "auto" or state.get("_review_task"):
        return []
    from tars.agentic.objective.conversation_transition import transition_is_continuation
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    primary = primary_scope_for_state(state)
    if primary is not None:
        selected_scope = primary.get("selected_scope") or (
            primary.get("question_option") or {}
        ).get("scope")
        previous_step = primary.get("previous_step_id")
        retained_work = previous_step and primary.get("request_step_id") == previous_step
        if primary.get("selected_new_goal") or selected_scope == "new_goal":
            return []
        if (not retained_work and not primary.get("selected_continuation")
                and selected_scope != "continuation"):
            return []
    elif not transition_is_continuation(state, user_text):
        return []
    turn_id = state.get("_current_turn_id")
    by_turn = state.get("_tool_pack_hydration_by_turn")
    if not isinstance(turn_id, int) or not isinstance(by_turn, dict):
        return []
    previous = by_turn.get(str(turn_id - 1))
    if not isinstance(previous, dict):
        return []
    view = state.get("_objective_compatibility")
    current_root = view.get("focused_root_id") if isinstance(view, dict) else None
    if not current_root or previous.get("root_id") != current_root:
        return []
    enabled = _requested_tool_packs(state)
    default_enabled = _default_enabled_packs(state)
    from tars.agentic.objective.objective_tool import tree_controls_read_only

    disallowed = {"editing", "planning"} if tree_controls_read_only(state) else set()
    added: list[str] = []
    for field in ("used_packs", "explicitly_requested_packs", "reused_continuation_packs"):
        for pack in previous.get(field, []):
            if (
                pack in _TOOL_PACK_CATALOG
                and pack not in enabled
                and pack not in default_enabled
                and pack not in disallowed
                and pack not in added
            ):
                added.append(pack)
    if added:
        turn_scratch(state)["_requested_tool_packs"] = [*enabled, *added]
        record = _tool_pack_turn_record(state)
        if record is not None:
            _append_packs(record, "prehydrated_packs", added)
            _append_packs(record, "reused_continuation_packs", added)
    return added


def _record_prehydrated_tool_pack_use(state: dict[str, Any] | None, tool_name: str) -> None:
    if state is None:
        return
    pack = _tool_schema_pack_for_name(tool_name)
    if not pack:
        return
    record = _tool_pack_turn_record(state)
    if record is None:
        return
    _append_packs(record, "used_packs", [pack])
    if pack not in record.get("prehydrated_packs", []):
        return
    used = record.get("used_prehydrated_packs", [])
    first_direct_use = pack not in used
    _append_packs(record, "used_prehydrated_packs", [pack])
    record["observed_direct_prehydrated_tool_calls"] = (
        int(record.get("observed_direct_prehydrated_tool_calls") or 0) + 1
    )
    if first_direct_use:
        record["avoided_model_rounds"] = 1


def _tool_schema_pack_for_name(name: str) -> str | None:
    if name in _EDITING_TOOLS:
        return "editing"
    if name in _PLANNING_TOOLS:
        return "planning"
    if name in _WEB_TOOLS:
        return "web"
    if name in _PROJECT_TOOLS:
        return "project"
    if name in _BROWSER_TOOLS:
        return "browser"
    if name in _MEDIA_TOOLS:
        return "media"
    if name in _MCP_TOOLS:
        return "mcp"
    if name in SESSION_MESSAGE_TOOLS:
        return "sessions"
    return None


def _default_enabled_packs(state: dict[str, Any] | None) -> set[str]:
    if not isinstance(state, dict) or state.get("_review_task"):
        return set()
    from tars.agentic.objective.objective_admission import answer_only_scope
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.objective.objective_storage import storage_for_state
    from tars.agentic.objective.objective_tool import tree_controls_read_only
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    primary = primary_scope_for_state(state)
    storage = storage_for_state(state)
    if not primary and storage is not None:
        sid = state.get("session_id") or state.get("id")
        if isinstance(sid, str) and sid.strip():
            try:
                tree = storage.runtime(sid).resume()
            except ObjectiveRuntimeError:
                return set()
            if answer_only_scope(state, tree):
                return set()
    read_only = tree_controls_read_only(state) and storage is not None
    profile = _tool_schema_profile_for_state(state)
    if profile == "full":
        return (set(_TOOL_PACK_CATALOG) - {"editing", "planning"}) if read_only else set(_TOOL_PACK_CATALOG)
    if profile == "core":
        return set() if read_only else {"editing", "planning"}
    if read_only:
        return set()
    if not primary:
        return {"editing", "planning"}
    execute_mode = str(state.get("_mode") or state.get("chat_mode") or "execute") == "execute"
    return {"editing"} if execute_mode else set()


def _exec_request_tool_pack(pack_name: str, state: dict[str, Any] | None) -> str:
    if _tool_schema_profile_for_state(state or {}) == "core":
        return (
            "ERROR: optional tool-pack hydration is disabled because "
            "TARS_TOOL_SCHEMA_PROFILE=core. Use the auto or full profile to "
            "enable optional tool schemas."
        )
    requested = str(pack_name or "").strip().lower()
    if requested not in {*_TOOL_PACK_CATALOG, "all"}:
        available = ", ".join(sorted(_TOOL_PACK_CATALOG))
        return f"ERROR: unknown tool pack '{pack_name}'. Available packs: {available}."
    enabled = _requested_tool_packs(state or {})
    default_enabled = _default_enabled_packs(state)
    requested_packs = list(_TOOL_PACK_CATALOG) if requested == "all" else [requested]
    added = [
        pack for pack in requested_packs
        if pack not in enabled and pack not in default_enabled
    ]
    if not added:
        enabled_list = ", ".join(requested_packs)
        return (
            f"Tool pack already enabled: {enabled_list}. "
            "Its tools are already available in your tool list."
        )
    enabled.extend(added)
    if state is not None:
        turn_scratch(state)["_requested_tool_packs"] = enabled
        turn_scratch(state)["_answer_only_tools_requested"] = state.get("_current_turn_id")
        record = _tool_pack_turn_record(state)
        if record is not None:
            record["request_tool_pack_calls"] += 1
            if record.get("prehydrated_packs"):
                record["fallback_request_tool_pack_calls"] += 1
            _append_packs(record, "explicitly_requested_packs", added)
    enabled_list = ", ".join(added)
    return (
        f"Tool pack enabled for the next model step: {enabled_list}. "
        "Continue the task now; the detailed tool schemas for that pack will be available."
    )


def _review_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the minimal read-only review surface."""
    return [
        tool for tool in tools if str(tool.get("name") or "") in _REVIEW_SCHEMA_TOOLS
    ]


def _answer_only_tools(
    tools: list[dict[str, Any]], state: dict[str, Any], *, profile: str,
) -> list[dict[str, Any]]:
    pack_requested = (state.get("_current_turn_id") is not None
                      and turn_scratch(state).get("_answer_only_tools_requested") == state["_current_turn_id"])
    requested_packs = _requested_tool_packs(state) if pack_requested else []
    selected = []
    for tool in tools:
        name = tool.get("name")
        if name == "RequestToolPack" and profile != "core":
            selected.append(tool)
        elif name in {"Read", "ReadChatAttachment", "QueryChatAttachment", "ReadProjectContext"}:
            selected.append(tool)
        elif name in {"ListObjectiveWork", "ListInvocationEvidence"}:
            selected.append(tool)
        elif name == "UpdateObjectiveTree":
            narrow = deepcopy(tool)
            narrow["description"] = (
                "When user direction clearly withdrew or replaced a required step, use "
                "retire_node. For a stale goal, reconcile_root or clear an obsolete "
                "focus. Otherwise answer without a tree update."
            )
            actions = narrow["parameters"]["properties"]["actions"]
            actions["maxItems"] = 2
            allowed = []
            for item in actions["items"]["anyOf"]:
                kind = item["properties"]["kind"]["const"]
                if kind == "reconcile_root":
                    allowed.append(item)
                elif kind == "retire_node":
                    allowed.append(item)
                elif kind == "change_focus":
                    item["properties"]["active_node_id"] = {"type": "null"}
                    allowed.append(item)
            actions["items"]["anyOf"] = allowed
            selected.append(narrow)
        elif (pack_requested and name in observation_tools_for_state(state)
              and (_tool_schema_pack_for_name(name) in requested_packs)):
            selected.append(tool)
    return selected


def _executor_available_tools(
    tools: list[dict[str, Any]], state: dict[str, Any],
) -> list[dict[str, Any]]:
    supported = remote_tools_for_state(state)
    available = []
    for tool in tools:
        name = str(tool.get("name") or "")
        if name == "QueryChatAttachment" and not state.get("csv_attachment_ids"):
            continue
        if name == "ReadChatAttachment" and not (
            state.get("csv_attachment_ids") or state.get("text_attachment_ids")
        ):
            continue
        if name in _MEDIA_TOOLS and not media_tool_configured(name):
            continue
        required = required_remote_tool(name)
        if supported is not None and required is not None and required not in supported:
            continue
        if supported is not None and name == "Task" and not remote_checkout_available(state):
            tool = deepcopy(tool)
            tool["description"] = "Run a read-only explore subagent in the current workspace."
            properties = tool["parameters"]["properties"]
            properties["subagent_type"]["enum"] = ["explore"]
            properties.pop("base_ref", None)
        available.append(tool)
    return available


def _tools_for_state(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the Responses tool schema for this turn.

    Tool schemas are billable input on every model step. The default ``auto``
    profile keeps the ordinary coding/control tools plus a tiny tool-pack
    request tool. Web research, project persistence/accounting, browser, media,
    and MCP schemas are hydrated only after the model explicitly requests that
    pack, so capability selection is semantic and not tied to user wording.
    Set ``TARS_TOOL_SCHEMA_PROFILE=full`` to force the historical all-tools shape.
    """
    from tars.agentic.terminal.terminal_repair_tools import controls_only

    if controls_only(state):
        return []

    turn_uid = state.get("_current_turn_uid")
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
    if (not primary_scope_for_state(state) and isinstance(turn_uid, str) and turn_uid
            and state.get("_objective_answer_only_pending_turn_uid") == turn_uid):
        is_remote = state.get("_tool_result_queue") is not None or bool(
            state.get("_remote_execution_required")
        )
        tools = _executor_available_tools(
            _TOOL_DEFINITIONS_RESPONSES_REMOTE if is_remote else TOOL_DEFINITIONS_RESPONSES, state,
        )
        allowed = observation_tools_for_state(state) - {"RequestToolPack"}
        from tars.agentic.objective.objective_storage import storage_for_state

        if storage_for_state(state) is None:
            allowed -= {"GetObjectiveConstraint", "ListObjectiveWork"}
        return [tool for tool in tools if tool.get("name") in allowed]
    is_remote = state.get("_tool_result_queue") is not None or bool(
        state.get("_remote_execution_required")
    )
    # Keep the schema identical across a turn's steps: tools precede the
    # instructions in the prompt, so adding one mid-turn voids the cached prefix.
    tools = _executor_available_tools(
        _TOOL_DEFINITIONS_RESPONSES_REMOTE if is_remote else TOOL_DEFINITIONS_RESPONSES, state,
    )
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    primary = primary_scope_for_state(state)
    from tars.agentic.primary.primary_tool_schema import core_planning_tools, planning_tools

    tools = planning_tools(tools, primary=bool(primary))
    from tars.agentic.objective.objective_storage import storage_for_state
    from tars.agentic.objective.objective_tool import tree_controls_read_only

    storage = storage_for_state(state)
    tree = None
    if storage is not None:
        tools = [tool for tool in tools if tool.get("name") != "TodoWrite"]
    if storage is None or tree_controls_read_only(state) and not primary:
        tools = [tool for tool in tools if tool.get("name") not in {
            "UpdateObjectiveTree", "VerifyObjectiveEvidence",
        }]
    elif tree_controls_read_only(state):
        narrowed = []
        for tool in tools:
            if tool.get("name") == "VerifyObjectiveEvidence":
                continue
            if tool.get("name") == "UpdateObjectiveTree":
                tool = deepcopy(tool)
                actions = tool["parameters"]["properties"]["actions"]
                actions["maxItems"] = 1
                actions["items"]["anyOf"] = [
                    choice for choice in actions["items"]["anyOf"]
                    if choice["properties"]["kind"].get("const") == "set_user_constraints"
                ]
                tool["description"] = (
                    "Record source-quoted user restrictions only, including in read-only "
                    "work. Call alone. This does not authorize file edits or other planning."
                )
            narrowed.append(tool)
        tools = narrowed
    if storage is None:
        tools = [tool for tool in tools if tool.get("name") not in {
            "GetObjectiveConstraint", "ListObjectiveWork",
        }]
    if (not primary and isinstance(turn_uid, str) and turn_uid
            and turn_scratch(state).get("_objective_control_only_turn_uid") == turn_uid):
        return []
    if tree_controls_read_only(state) and storage is not None:
        allowed = observation_tools_for_state(state)
        if primary and state.get("_objective_delegation") is None:
            allowed = allowed | {"UpdateObjectiveTree"}
        tools = [tool for tool in tools if tool.get("name") in allowed]
    if storage is not None:
        from tars.agentic.objective.objective_tool import control_only_root_receipt

        tree = storage.runtime(state.get("session_id") or state.get("id")).resume()
        if control_only_root_receipt(tree, turn_uid) is not None:
            return []
        if tree.has_deferred_successor(turn_uid):
            return [tool for tool in tools if tool.get("name") in {
                "UpdateObjectiveTree", "AskQuestion", "GetObjectiveConstraint",
                "ListInvocationEvidence",
            }]
        if (not primary and tree.mutation_allowed and tree.focused_root_id
                and tree.active_node_id is None):
            from tars.agentic.objective.objective_delivery_criteria import _HEAD_CHECK

            allowed = observation_tools_for_state(state) | {
                "UpdateObjectiveTree", "NewPrDelivery",
            }
            root = tree.nodes[tree.focused_root_id]
            if root.status not in {"completed", "cancelled", "superseded"}:
                allowed = allowed | {"Shell"}
            narrowed = []
            for tool in tools:
                name = tool.get("name")
                if name not in allowed:
                    continue
                if name == "Shell":
                    tool = deepcopy(tool)
                    tool["description"] = (
                        "Check the delivered branch and upstream before refreshing its SHA."
                    )
                    tool["parameters"]["properties"]["command"] = {
                        "type": "string", "const": _HEAD_CHECK,
                    }
                narrowed.append(tool)
            tools = narrowed
    if state.get("_review_task"):
        filtered = _review_tools(tools)
        schema_chars = len(
            json.dumps(filtered, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
        _log.info(
            "tool_schema_profile=pr_review sent_tools=%d schema_chars=%d",
            len(filtered),
            schema_chars,
        )
        return filtered
    profile = _tool_schema_profile_for_state(state)
    if (primary and profile == "auto" and not tree_controls_read_only(state)
            and "planning" not in _requested_tool_packs(state)):
        tools = core_planning_tools(tools, settled_root=primary.get("retained_settled_root", False))
    if tree is not None:
        from tars.agentic.objective.objective_admission import answer_only_scope

        if answer_only_scope(state, tree):
            return _answer_only_tools(tools, state, profile=profile)
    if profile == "full":
        return tools
    if profile == "core":
        filtered = [
            tool
            for tool in tools
            if str(tool.get("name") or "") not in (
                _OPTIONAL_SCHEMA_TOOLS - _EDITING_TOOLS - _PLANNING_TOOLS
            )
            and str(tool.get("name") or "") != "RequestToolPack"
        ]
    else:
        execute_mode = str(state.get("_mode") or state.get("chat_mode") or "execute") == "execute"
        optional = (
            (_OPTIONAL_SCHEMA_TOOLS - _EDITING_TOOLS if execute_mode else _OPTIONAL_SCHEMA_TOOLS)
            if primary
            else _OPTIONAL_SCHEMA_TOOLS - _EDITING_TOOLS - _PLANNING_TOOLS
        )
        filtered = [
            tool for tool in tools if str(tool.get("name") or "") not in optional
        ]
        present = {str(tool.get("name") or "") for tool in filtered}
        for pack in _requested_tool_packs(state):
            for tool in tools:
                name = str(tool.get("name") or "")
                if _tool_schema_pack_for_name(name) == pack and name not in present:
                    filtered.append(tool)
                    present.add(name)
    omitted = len(tools) - len(filtered)
    if omitted:
        schema_chars = len(
            json.dumps(filtered, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
        _log.info(
            "tool_schema_profile=%s enabled_packs=%s omitted_optional_tools=%d "
            "sent_tools=%d schema_chars=%d",
            profile,
            ",".join(_requested_tool_packs(state)) or "none",
            omitted,
            len(filtered),
            schema_chars,
        )
    return filtered
