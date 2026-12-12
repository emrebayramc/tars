"""Shared provider request helpers.

`completion_kwargs_for_model` exists because reasoning models (gpt-5*, o-series) consume
their entire `max_tokens` budget on hidden reasoning tokens and emit empty content unless
told to reason minimally with a much larger `max_completion_tokens` cap.

Real bug history: a small classifier call returned empty strings with `max_tokens=16`
because the entire budget was burned on reasoning.
Output parameter for reasoning models is `max_completion_tokens`, not `max_tokens`.
"""

from __future__ import annotations

import os
from typing import Any

_DEFAULT_REASONING_MODEL_PREFIXES = "gpt-5,gpt-6,o1,o3,o4"


def _model_id(model: str) -> str:
    """The model or deployment name without its provider prefix."""
    return model.split("/", 1)[1].lower() if "/" in model else model.lower()


def is_reasoning_model(model: str) -> bool:
    """True if the model takes `reasoning_effort` and counts reasoning against its output cap.

    Matches the model or deployment name against the comma-separated prefixes in
    TARS_REASONING_MODELS (default gpt-5,gpt-6,o1,o3,o4). Set it for deployments
    whose names do not start with the base model name.
    """
    if not model:
        return False
    raw = os.environ.get("TARS_REASONING_MODELS")
    prefixes = (raw if raw is not None else _DEFAULT_REASONING_MODEL_PREFIXES).split(",")
    name = _model_id(model)
    return any(prefix.strip() and name.startswith(prefix.strip().lower()) for prefix in prefixes)


def supported_reasoning_effort(model: str, effort: str) -> str:
    """GPT-6 deployments reject the legacy `minimal` effort; use their lowest supported tier."""
    if effort == "minimal" and _model_id(model).startswith("gpt-6"):
        return "low"
    return effort


def sampling_kwargs_for_model(model: str, *, temperature: float) -> dict[str, Any]:
    """Leave reasoning-model sampling at its supported provider default.

    Newer Azure deployments may require fixed-default sampling, so avoid sending
    non-default temperatures to reasoning models.
    """
    if is_reasoning_model(model):
        return {}
    return {"temperature": temperature}


def completion_kwargs_for_model(
    model: str,
    *,
    short_output_tokens: int,
    reasoning_effort: str = "minimal",
    reasoning_completion_tokens: int = 1024,
) -> dict[str, Any]:
    """Build the model-specific kwargs for short-output completions.

    For reasoning models: passes `reasoning_effort` and `max_completion_tokens` (large enough
    to cover hidden reasoning tokens plus the actual output).

    For non-reasoning models: passes a tight `max_tokens` matching the expected output length.

    Caller is responsible for `model`, `messages`, `temperature`, `force_timeout`, auth kwargs.
    """
    if is_reasoning_model(model):
        return {
            "reasoning_effort": supported_reasoning_effort(model, reasoning_effort),
            "max_completion_tokens": reasoning_completion_tokens,
        }
    if model.startswith("local/"):
        # TARS cannot tell from the name whether a served model thinks, and local
        # servers count reasoning against max_tokens; a thinking model can spend the
        # whole budget and return no answer, so ask for minimal thinking explicitly.
        return {
            "reasoning_effort": "none" if reasoning_effort == "minimal" else reasoning_effort,
            "max_tokens": max(short_output_tokens, reasoning_completion_tokens),
        }
    return {"max_tokens": short_output_tokens}


def assistant_completion_text(message: Any) -> str:
    """Normalize OpenAI chat ``message.content`` to plain text.

    Content may be a string or a list of parts (e.g. ``{\"type\": \"text\", \"text\": \"...\"}``).
    """
    content = getattr(message, "content", None)
    if content is None and isinstance(message, dict):
        content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                t = block.get("type")
                if t in ("text", "output_text"):
                    parts.append(block.get("text") or "")
            else:
                t = getattr(block, "type", None)
                if t in ("text", "output_text"):
                    parts.append(str(getattr(block, "text", "") or ""))
        return "".join(parts)
    return ""
