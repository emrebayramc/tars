from __future__ import annotations

import math


def fmt_int(n: int) -> str:
    if n >= 10**18:
        digits = max(1, int((n.bit_length() - 1) * math.log10(2)) + 1)
        return f"~1e{digits - 1}"
    if n >= 1_000_000:
        whole = n // 1_000_000
        tenth = (n % 1_000_000) * 10 // 1_000_000
        return f"{whole}.{tenth}M"
    if n >= 1_000:
        whole = n // 1_000
        tenth = (n % 1_000) * 10 // 1_000
        return f"{whole}.{tenth}k"
    return str(n)


def fmt_cost(cost: float | None) -> str:
    if cost is None:
        return "unavailable"
    if cost < 0.01:
        return f"~${cost:.4f}"
    if cost >= 1_000_000:
        return f"~${cost:.3g}"
    return f"~${cost:.2f}"
