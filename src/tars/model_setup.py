"""First-run model settings for the desktop app: list a provider's models, then test and save one."""
from __future__ import annotations

import os
from pathlib import Path

import openai

from tars.model_provider import ModelConfigurationError, connection_kwargs, probe_model_connection

SETUP_KEYS = frozenset({
    "TARS_AGENTIC_MODEL",
    "OPENAI_API_KEY", "OPENAI_BASE_URL",
    "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
    "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_API_VERSION",
    "TARS_LOCAL_BASE_URL",
})


def apply_settings(values: dict[str, str]) -> None:
    """Use these settings in this process. An empty value clears what the shell set."""
    from tars.server.routes_settings import _setting_value

    unknown = sorted(set(values) - SETUP_KEYS)
    if unknown:
        raise ModelConfigurationError(f"Unknown settings: {', '.join(unknown)}")
    for key, raw in values.items():
        value = _setting_value(key, raw)
        if value:
            os.environ[key] = value
        else:
            os.environ.pop(key, None)


def list_models(provider: str) -> list[str]:
    """The provider's models, newest first. Azure has no list that an API key can read."""
    if provider == "azure":
        return []
    connection = connection_kwargs(f"{provider}/")
    if provider == "anthropic":
        import anthropic

        client = anthropic.Anthropic(
            api_key=connection["api_key"], base_url=connection["api_base"], timeout=15, max_retries=1,
        )
        return [model.id for model in client.models.list(limit=100)]
    client = openai.OpenAI(
        api_key=connection["api_key"], base_url=connection["api_base"], timeout=15, max_retries=1,
    )
    models = sorted(client.models.list(), key=lambda model: model.created or 0, reverse=True)
    return [model.id for model in models]


def test_and_save(folder: str, values: dict[str, str]) -> None:
    """Send the model one short request, then write the settings to the folder's `.env`."""
    from tars.server.routes_settings import _write_env_file

    probe_model_connection(os.environ.get("TARS_AGENTIC_MODEL", ""))
    path = Path(folder) / ".env"
    path.touch(mode=0o600)
    _write_env_file(folder, {key: value.strip() for key, value in values.items()})
