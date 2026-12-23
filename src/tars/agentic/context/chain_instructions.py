"""Track accepted instruction layers for response-chain revision checks."""

from __future__ import annotations

from typing import Any

from tars.runtime_context import turn_scratch


def _layers(instructions: str, segments: list[tuple[str, str]] | None) -> dict[str, str]:
    if not segments or "".join(text for _, text in segments) != instructions:
        return {"instructions": instructions}
    layers: dict[str, str] = {}
    for name, text in segments:
        layers[name] = layers.get(name, "") + text
    return layers


def record_instruction_payload(
    state: dict[str, Any], *, response_id: str, instructions: str,
    segments: list[tuple[str, str]] | None,
) -> None:
    """Persist only accepted guidance alongside its provider response identity."""
    from tars.agentic.objective.objective_chain_revision import objective_projection_scope
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    scope = primary_scope_for_state(state) or {}
    state.setdefault("_response_chaining", {})["instruction_payload"] = {
        "response_id": response_id,
        "instructions": instructions,
        "segments": segments,
        "layers": _layers(instructions, segments),
        "objective_revision": state.get("_objective_revision"),
        "objective_root_id": scope.get("root_id"),
        "primary_turn_uid": scope.get("turn_uid"),
        "objective_projection_scope": objective_projection_scope(state),
        "objective_projection_in_chain": (
            turn_scratch(state).get("_objective_projection_in_chain") is True
        ),
        "primary_scope_record": turn_scratch(state).get("_primary_scope_record_in_chain"),
    }
