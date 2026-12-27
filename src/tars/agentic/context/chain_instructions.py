"""Track accepted instruction layers for response-chain revision checks."""

from __future__ import annotations

import os
from typing import Any

from tars.runtime_context import turn_scratch

_OFF = {"0", "false", "no", "off"}
_ON = {"1", "true", "yes", "on"}


def _layers(instructions: str, segments: list[tuple[str, str]] | None) -> dict[str, str]:
    if not segments or "".join(text for _, text in segments) != instructions:
        return {"instructions": instructions}
    layers: dict[str, str] = {}
    for name, text in segments:
        layers[name] = layers.get(name, "") + text
    return layers


def instructions_in_input(model: str) -> bool:
    """Whether to send instructions as a leading developer message.

    Azure renders the `instructions` field after the conversation, so every call
    pays for it uncached. As the first input message it stays in the cached prefix.
    """
    flag = os.environ.get("TARS_INSTRUCTIONS_IN_INPUT", "").strip().lower()
    if flag in _OFF or model.startswith(("anthropic/", "local/")):
        return False
    return flag in _ON or model.startswith("azure/")


def place_instructions(
    state: dict[str, Any], *, instructions: str, segments: list[tuple[str, str]] | None,
    input_items: list[Any], previous_response_id: str | None,
) -> tuple[list[Any], bool]:
    """Return the input to send and whether it carries the instructions.

    A fresh request leads with the instructions. A chained request adds nothing
    when the chain already holds the same instructions, and only the changed
    sections when they differ. A chain started with the `instructions` field
    keeps using it.
    """
    if not previous_response_id:
        return [{"role": "developer", "content": instructions}, *input_items], True
    payload = (state.get("_response_chaining") or {}).get("instruction_payload")
    if not (
        isinstance(payload, dict) and payload.get("instructions_in_input") is True
        and payload.get("response_id") == previous_response_id
    ):
        return list(input_items), False
    if payload.get("instructions") == instructions:
        return list(input_items), True
    before = payload.get("layers") or {}
    after = _layers(instructions, segments)
    if set(before) != set(after) and ("instructions" in before or "instructions" in after):
        changed, removed = list(after), []
        note = "Instructions update: the instructions below replace all earlier instructions."
    else:
        changed = [name for name, text in after.items() if before.get(name) != text]
        removed = [name for name in before if name not in after]
        note = ("Instructions update: each section below replaces the section of the same "
                "name in the earlier instructions.")
    parts = [note]
    parts += [f"<{name}>\n{after[name]}\n</{name}>" for name in changed]
    parts += [f"The <{name}> section of the earlier instructions no longer applies." for name in removed]
    return [*input_items, {"role": "developer", "content": "\n\n".join(parts)}], True


def stream_request_kwargs(
    base: dict[str, Any], *, input_items: list[Any], instructions: str, instructions_in_input: bool,
) -> dict[str, Any]:
    """The streamed request, with the instructions in exactly one place."""
    kwargs = {**base, "input": input_items, "stream": True}
    if instructions_in_input:
        kwargs.pop("instructions", None)
    else:
        kwargs["instructions"] = instructions
    return kwargs


def record_instruction_payload(
    state: dict[str, Any], *, response_id: str, instructions: str,
    segments: list[tuple[str, str]] | None, instructions_in_input: bool = False,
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
        "instructions_in_input": instructions_in_input,
        "objective_revision": state.get("_objective_revision"),
        "objective_root_id": scope.get("root_id"),
        "primary_turn_uid": scope.get("turn_uid"),
        "objective_projection_scope": objective_projection_scope(state),
        "objective_projection_in_chain": (
            turn_scratch(state).get("_objective_projection_in_chain") is True
        ),
        "primary_scope_record": turn_scratch(state).get("_primary_scope_record_in_chain"),
    }
