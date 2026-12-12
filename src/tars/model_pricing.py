from __future__ import annotations

from tars.configured_pricing import configured_model_pricing


def model_price_overrides() -> dict[str, dict[str, float | int]]:
    """USD token rates by exact model ID, supplied only through TARS_MODEL_PRICING.

    TARS bundles no provider price list: rates depend on the operator's account,
    region and agreement. A model without a configured tariff has unknown cost.
    """
    return {
        model: dict(profile["rates"])
        for model, profile in configured_model_pricing().items()
    }
