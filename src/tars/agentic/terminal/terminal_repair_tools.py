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
