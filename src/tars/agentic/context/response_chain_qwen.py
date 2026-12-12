"""Qwen response-chain identity and retention, without persisting client secrets."""

from __future__ import annotations

import time
from hashlib import sha256
from json import dumps
from typing import Any

_MAX_AGE_SECONDS = 7 * 24 * 60 * 60 - 60 * 60


def connection_fingerprint(state: dict[str, Any], model: str) -> str:
    from tars import model_provider
    from tars.runtime_context import turn_resources

    connection = model_provider.connection_kwargs(
        model, turn_resources(state).qwen_connection,
    )
    identity = dumps(
        [connection["api_base"], connection["api_key"]], separators=(",", ":"),
    )
    return sha256(identity.encode()).hexdigest()


def response_expired(recorded_at: Any) -> bool:
    return (not isinstance(recorded_at, (int, float))
            or time.time() - recorded_at >= _MAX_AGE_SECONDS)
