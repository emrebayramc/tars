"""Validate executor-reported clocks separately from server timestamps."""

from math import isfinite

FIELDS = frozenset({
    "executor_received_at", "executor_started_at", "executor_finished_at",
    "executor_duration_seconds", "process_started_at", "process_exited_at",
    "process_duration_seconds", "callback_sent_at", "callback_attempt",
})


def execution_timing(raw):
    if not isinstance(raw, dict):
        return None
    timing = {
        key: value for key, value in raw.items()
        if key in FIELDS and type(value) in (int, float) and isfinite(value) and value >= 0
    }
    for key in ("executor_clock_domain", "callback_clock_domain"):
        value = raw.get(key)
        if isinstance(value, str) and 0 < len(value) <= 160:
            timing[key] = value
    return timing or None
