"""Tool visibility while the primary model repairs its terminal decision."""
from tars.runtime_context import turn_scratch
from tars.turn_steering import steering_pending


def _steering_replaces_repair(state, scratch):
    if not steering_pending(state):
        return False
    for key in ("_terminal_control_repair_only", "_completion_rejection_used", "_citation_repair_source",
                "_terminal_repair_was_working", "_terminal_proposal_repair", "_completion_citation_repair"):
        scratch.pop(key, None)
    return True


def controls_only(state):
    scratch = turn_scratch(state)
    return bool(scratch.get("_terminal_control_repair_only")) and not _steering_replaces_repair(state, scratch)


def read_repair_tools(state, tools):
    scratch = turn_scratch(state)
    repair = scratch.get("_completion_citation_repair")
    if not repair or _steering_replaces_repair(state, scratch) or repair.get("can_resume"):
        return tools
    return [tool for tool in tools if tool.get("name") == "Read"] if any(
        f["issue"] == "stale_read" for f in repair["failures"]
    ) else []


def cache_preserving_tools(model, narrowed, turn_tools):
    """Send a narrowed tool set without voiding the cached prompt prefix.

    Tool schemas precede the instructions in the prompt, so a repair or
    answer-only step that drops tools re-sends the whole conversation at the
    uncached rate. On OpenAI Responses models the turn's own schema is sent
    unchanged and the narrowing moves to tool_choice, which the API enforces.
    Returns (tools to send, tool_choice or None).
    """
    from tars.agentic.terminal.terminal_transport import uses_terminal_tool

    if (not turn_tools or narrowed is turn_tools or uses_terminal_tool(model)
            or not str(model).startswith(("azure/", "openai/"))):
        return narrowed, None
    names = [tool.get("name") for tool in narrowed]
    by_name = {tool.get("name"): tool for tool in turn_tools}
    if len(names) == len(by_name) or not set(names) <= set(by_name) or None in by_name:
        return narrowed, None
    if not names:
        return turn_tools, "none"
    return turn_tools, {"type": "allowed_tools", "mode": "auto", "tools": [
        {"type": by_name[name].get("type", "function"), "name": name} for name in names
    ]}
