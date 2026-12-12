"""Operator-supplied USD tariffs for providers without a verified bundled rate."""
from __future__ import annotations

import json
import os
import sys
from functools import lru_cache

_TOKEN_RATES = (
    "input_cost_per_token", "cache_read_input_token_cost", "output_cost_per_token",
)
_MULTIPLIERS = ("long_context_input_multiplier", "long_context_output_multiplier")


@lru_cache(maxsize=1)
def configured_model_pricing():
    """Load once per process so estimated cost and ledger provenance use one tariff."""
    raw = os.environ.get("TARS_MODEL_PRICING", "").strip()
    if not raw:
        return {}
    configured = json.loads(raw)
    if not isinstance(configured, dict):
        raise ValueError("TARS_MODEL_PRICING must be a model-to-tariff JSON object")
    result = {}
    for model, profile in configured.items():
        if not model or model != model.strip() or not isinstance(profile, dict):
            raise ValueError("TARS_MODEL_PRICING needs exact model IDs and tariff objects")
        allowed = {*_TOKEN_RATES, *_MULTIPLIERS, "long_context_threshold", "source"}
        if set(profile) - allowed or any(key not in profile for key in _TOKEN_RATES):
            raise ValueError(f"TARS_MODEL_PRICING {model}: supply all three USD token rates")
        source = profile.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"TARS_MODEL_PRICING {model}: a tariff source is required")
        rates = {key: profile[key] for key in _TOKEN_RATES}
        rates.update({key: profile.get(key, 1.0) for key in _MULTIPLIERS})
        for key, value in rates.items():
            if type(value) not in (int, float) or not 0 <= value <= sys.float_info.max:
                raise ValueError(f"TARS_MODEL_PRICING {model}: {key} must be finite and nonnegative")
            if key in _MULTIPLIERS and value == 0:
                raise ValueError(f"TARS_MODEL_PRICING {model}: {key} must be positive")
        threshold = profile.get("long_context_threshold", 0)
        if type(threshold) is not int or threshold < 0:
            raise ValueError(f"TARS_MODEL_PRICING {model}: long_context_threshold must be nonnegative")
        rates["long_context_threshold"] = threshold
        result[model] = {"rates": rates, "source": source.strip()}
    return result
