"""Task 4: optional TPM-style routing from measured Responses input size.

Char counts use the same buckets as ``breakdown_agentic_input`` (rough token proxy: /4).
Defaults preserve quality but avoid the expensive long-context reasoning tier: high
reasoning is capped to medium once the measured prompt, including tool schemas,
approaches the 272k-token long-context billing threshold. Set the threshold envs
to 0 to disable.
"""

from __future__ import annotations

import os
from typing import Any

_EFFORT_RANK = {
    "max": 5,
    "xhigh": 4,
    "high": 3,
    "medium": 2,
    "low": 1,
    "minimal": 1,
    "none": 0,
}
_RANK_EFFORT = {5: "max", 4: "xhigh", 3: "high", 2: "medium", 1: "low", 0: "none"}


def tpm_cap_reasoning_effort(effort: str, total_chars: int) -> str:
    """Lower reasoning effort when context exceeds char thresholds."""
    t_high = int(os.environ.get("TARS_TPM_CAP_EFFORT_HIGH_AT_CHARS") or "900000")
    t_med = int(os.environ.get("TARS_TPM_CAP_EFFORT_MEDIUM_AT_CHARS") or "0")
    r = _EFFORT_RANK.get(effort, 2)
    cap = 5
    if t_med > 0 and total_chars >= t_med:
        cap = 1
    elif t_high > 0 and total_chars >= t_high:
        cap = 2
    out_r = min(r, cap)
    return _RANK_EFFORT[out_r]


def tpm_route_model(base_model: str, total_chars: int) -> str:
    """If ``TARS_TPM_ROUTE_MODEL`` and ``TARS_TPM_ROUTE_MODEL_MIN_CHARS`` are set and
    ``total_chars`` meets the minimum, return the alternate model id."""
    alt = (os.environ.get("TARS_TPM_ROUTE_MODEL") or "").strip()
    min_c = int(os.environ.get("TARS_TPM_ROUTE_MODEL_MIN_CHARS") or "0")
    if alt and min_c > 0 and total_chars >= min_c:
        return alt
    return base_model


def agentic_context_total_chars(
    instructions: str,
    input_items: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> int:
    from tars.agentic.context.context_telemetry import breakdown_agentic_input

    return int(breakdown_agentic_input(instructions, input_items, tools=tools)["total_chars"])
