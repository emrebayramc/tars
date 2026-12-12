"""Configured model selection.

TARS ships no built-in model or deployment names. Every tier falls back to
TARS_AGENTIC_MODEL, which names the model with its provider prefix:
``azure/<deployment>`` (AZURE_OPENAI_*), ``openai/<model>`` (OPENAI_API_KEY,
optionally OPENAI_BASE_URL), ``anthropic/<model>`` (ANTHROPIC_API_KEY) or
``local/<model>`` (TARS_LOCAL_BASE_URL, a local server such as Ollama).
"""
from __future__ import annotations

import os

__all__ = ["default_model", "require_model_configuration"]

_SETUP_HINT = (
    "Set TARS_AGENTIC_MODEL to azure/<deployment> (with AZURE_OPENAI_API_KEY, "
    "AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_API_VERSION), openai/<model> "
    "(with OPENAI_API_KEY), anthropic/<model> (with ANTHROPIC_API_KEY), "
    "local/<model> (with TARS_LOCAL_BASE_URL) or qwencloud/<model> (with "
    "QWEN_API_KEY and QWEN_API_BASE). See .env.example."
)


def default_model() -> str:
    """The model every unset tier uses; there is no built-in fallback."""
    from tars.model_provider import ModelConfigurationError

    model = os.environ.get("TARS_AGENTIC_MODEL", "").strip()
    if not model:
        raise ModelConfigurationError(f"TARS_AGENTIC_MODEL is not set. {_SETUP_HINT}")
    return model


def require_model_configuration() -> None:
    """Fail at startup when the default model or its provider is not configured."""
    from tars.model_provider import connection_kwargs

    connection_kwargs(default_model())
