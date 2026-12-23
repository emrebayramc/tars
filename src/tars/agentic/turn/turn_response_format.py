"""Shape terminal output for the current turn."""
from __future__ import annotations

from copy import deepcopy

from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
from tars.agentic.turn.run_loop_helpers import terminal_response_text_format
from tars.agentic.turn.turn_model_configuration import response_verbosity


def response_format_for_iteration(state, effort, iteration):
    payload = terminal_response_text_format(
        verbosity=response_verbosity(state, effort, iteration),
    )
    payload = deepcopy(payload)
    scope = primary_scope_for_state(state)
    properties = payload["format"]["schema"]["properties"]
    # constraint_selection keeps one shape for the whole turn: the response format
    # precedes the conversation in the prompt, so narrowing it once restrictions are
    # declared would void the cached prefix of the next model step. Its schema already
    # asks for null when restrictions are unchanged.
    from tars.agentic.objective.objective_tool import tree_controls_read_only

    if scope is None or tree_controls_read_only(state):
        properties["work_selection"] = {
            "type": "null",
            "description": "Work-tree mutation is unavailable in this turn. Return null.",
        }
    return payload
