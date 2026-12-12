"""Shape terminal output to the current turn's restriction-declaration phase."""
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
    if scope is None or scope.get("constraints_selected"):
        # Already-declared restrictions change through the explicit planning tool.
        properties["constraint_selection"] = {
            "type": "null",
            "description": (
                "Restrictions are already declared or no primary turn is active. "
                "Return null. Use UpdateObjectiveTree before answering if the declared "
                "restrictions need an explicit change."
            ),
        }
    from tars.agentic.objective.objective_tool import tree_controls_read_only

    if scope is None or tree_controls_read_only(state):
        properties["work_selection"] = {
            "type": "null",
            "description": "Work-tree mutation is unavailable in this turn. Return null.",
        }
    return payload
