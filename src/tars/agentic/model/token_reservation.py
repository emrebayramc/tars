from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from math import ceil, floor
from typing import Any

from tars.agentic.context.context_pressure import _model_context_window_tokens
from tars.agentic.context.response_chaining import _response_chain_pressure_fraction
from tars.runtime_context import turn_scratch


class RequestCapacityError(ValueError):
    """A valid request cannot fit the current model's configured context."""


def request_envelope(instructions, tools, response_format=None) -> dict[str, Any]:
    """Identify request-level fields already included in provider input usage."""
    components = {
        "instructions": instructions or "",
        "tools": json.dumps(
            tools, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ) if tools else "",
        "response_format": json.dumps(response_format, ensure_ascii=False) if response_format else "",
    }
    return {
        name: {"sha256": sha256(text.encode()).hexdigest(), "chars": len(text)}
        for name, text in components.items()
    }


def record_request_envelope(state, *, response_id, envelope) -> None:
    if response_id:
        state.setdefault("_response_chaining", {})["request_envelope"] = {
            "response_id": response_id, "components": envelope,
        }


@dataclass(frozen=True)
class RequestBudget:
    context_window: int
    input_tokens: int
    available_output: int
    requested_output: int
    tokens_per_char: float
    safety_margin: int

    @property
    def response_reserve(self) -> int:
        return min(self.requested_output, 4096, max(16, self.context_window // 10))

    @property
    def needs_compaction(self) -> bool:
        return (
            self.input_tokens >= self.context_window * _response_chain_pressure_fraction()
            or self.available_output < self.response_reserve
        )

    @property
    def input_character_limit(self) -> int:
        tokens = min(
            int(self.context_window * _response_chain_pressure_fraction()),
            self.context_window - self.safety_margin - self.response_reserve,
        )
        return max(0, floor(tokens / self.tokens_per_char))

    def output_tokens(self) -> int:
        if self.requested_output < 16:
            raise ValueError("The configured model output allowance must be at least 16 tokens.")
        if self.available_output < 16:
            raise RequestCapacityError(
                "The retained request cannot fit the configured model context with response "
                f"capacity: estimated input={self.input_tokens}, "
                f"context window={self.context_window}, available output={self.available_output}, "
                "provider minimum output=16. "
                "Compacted evidence remains retrievable; no tool work was discarded."
            )
        return min(self.requested_output, self.available_output)


def request_budget(
    model: str, requested: int, prompt_chars: int, *,
    state: dict[str, Any] | None = None, chained: bool = False,
    envelope: dict[str, Any] | None = None,
) -> RequestBudget:
    window = _model_context_window_tokens(model)
    prior_tokens = 0
    reused_chars = 0
    if chained and state is not None:
        chain = state.get("_response_chaining")
        if isinstance(chain, dict):
            prior_input = max(0, int(chain.get("candidate_input_tokens") or 0))
            prior_tokens = prior_input
            prior_tokens += max(0, int(chain.get("candidate_output_tokens") or 0))
            accepted = chain.get("request_envelope")
            if (prior_input and envelope and isinstance(accepted, dict)
                    and accepted.get("response_id") == chain.get("candidate_response_id")):
                components = accepted.get("components") or {}
                # Prior usage already includes unchanged request-level fields.
                # New input items still accumulate; changed or untracked fields
                # retain the conservative full-envelope estimate.
                reused_chars = sum(
                    value["chars"] for name, value in envelope.items()
                    if components.get(name) == value
                )
    densities = {}
    if state is not None:
        densities = turn_scratch(state).get("_request_token_densities") or {}
    density = max(0.25, float(densities.get(model, 0.25)))
    estimated_input = ceil(max(0, prompt_chars - reused_chars) * density) + prior_tokens
    safety_margin = max(4_096, window // 20)
    return RequestBudget(
        window, estimated_input, window - estimated_input - safety_margin,
        requested, density, safety_margin,
    )


def record_token_density(
    state: dict[str, Any], *, model: str, prompt_chars: int, input_tokens: int,
    chained: bool, image_blocks: int,
) -> None:
    """Calibrate local replay estimates from full text requests, never chain deltas."""
    if chained or image_blocks or prompt_chars <= 0 or input_tokens <= 0:
        return
    densities = turn_scratch(state).setdefault("_request_token_densities", {})
    densities[model] = max(float(densities.get(model, 0.25)), input_tokens / prompt_chars)
