"""Identify stale Objective Tree projections in cross-turn provider chains."""
from __future__ import annotations

import re


def objective_projection_scope(state):
    from tars.agentic.primary.primary_authority import authority_environment
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
    from tars.runtime_context import turn_scratch

    scope = primary_scope_for_state(state)
    authority = state.get("_primary_prompt_authority") or {}
    if (not scope or not scope.get("root_id")
            or state.get("_objective_delegation") is not None
            or scope.get("revision") != state.get("_objective_revision")
            or not authority.get("scope")
            or not turn_scratch(state).get("_iteration_objective_projection")):
        return None
    return {
        "root_id": scope["root_id"], "restrictions": authority["scope"],
        "working_dir": state.get("_turn_working_dir") or state.get("working_dir"),
        **authority_environment(state),
    }


def can_refresh_objective_projection(state, chain):
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
    from tars.runtime_context import turn_scratch

    scope = primary_scope_for_state(state)
    payload = chain.get("instruction_payload")
    if not (
        scope is not None and state.get("_objective_delegation") is None
        and scope.get("revision") == state.get("_objective_revision")
        and isinstance(payload, dict) and bool(scope.get("root_id"))
        and bool(turn_scratch(state).get("_iteration_objective_projection"))
    ):
        return False
    prior_uid = payload.get("primary_turn_uid")
    if prior_uid == scope["turn_uid"]:
        return True
    if payload.get("objective_root_id") != scope["root_id"]:
        return False
    prior_id, current_id = chain.get("candidate_turn_id"), state.get("_current_turn_id")
    recorded = payload.get("objective_projection_scope")
    if (not prior_uid or type(prior_id) is not int or current_id != prior_id + 1
            or payload.get("response_id") != chain.get("candidate_response_id")
            or payload.get("objective_projection_in_chain") is not True
            or not isinstance(recorded, dict) or recorded != objective_projection_scope(state)):
        return False
    required = chain.get("required_tool_call_ids") or []
    terminal = chain.get("terminal_output")
    if required and (not isinstance(terminal, dict)
                     or required != [terminal.get("call_id")]
                     or not isinstance(terminal.get("output"), str)):
        return False
    prior = next((turn for turn in reversed(state.get("turns") or [])
                  if isinstance(turn, dict) and turn.get("turn_id") == prior_id
                  and turn.get("turn_uid") == prior_uid), {})
    outcome = (prior.get("extras") or {}).get("outcome") or {}
    return (
        prior.get("status") == "completed" and outcome.get("status") == "completed"
        and outcome.get("source") == "primary_agent"
    )


def objective_revision_changed(state, chain):
    payload = chain.get("instruction_payload")
    revision = state.get("_objective_revision")
    recorded = payload.get("objective_revision") if isinstance(payload, dict) else None
    if isinstance(recorded, int) and isinstance(revision, int):
        return recorded != revision
    layers = payload.get("layers") if isinstance(payload, dict) else None
    projection = layers.get("objective_tree") if isinstance(layers, dict) else None
    if not isinstance(projection, str) or not isinstance(revision, int):
        return False
    prior = re.search(r'<objective_tree revision="(\d+)">', projection)
    return prior is not None and int(prior.group(1)) != revision
