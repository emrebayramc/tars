"""Coverage of the lines or listing actually returned by a Read."""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

_NUMBERED_LINE = re.compile(r" *([0-9]+)\|")
_CLIPPED_LINE_NOTICES = ("\u2026(truncated,", "--- READ_FILE: output incomplete")
_UNKNOWN_COVERAGE = "Read coverage unknown"
_COVERAGE_LABELS = {"directory listing", "file outline", _UNKNOWN_COVERAGE}
LineSpan = tuple[int, int]


def read_coverage(output: str) -> LineSpan | str:
    if output.startswith("Directory entries:\n") or output == "(empty directory)":
        return "directory listing"
    if output.startswith("FILE TOO LARGE ("):
        return "file outline"
    start = end = 0
    for line in output.splitlines():
        match = _NUMBERED_LINE.match(line)
        if match is None:
            if line.startswith(_CLIPPED_LINE_NOTICES):
                end -= 1
            break
        number = int(match[1])
        if end and number != end + 1:
            break
        start = start or number
        end = number
    return (start, end) if 0 < start <= end else _UNKNOWN_COVERAGE


def read_receipt_coverage(entry: dict[str, Any]) -> LineSpan | str:
    stored = entry.get("read_coverage")
    if isinstance(stored, str) and stored in _COVERAGE_LABELS:
        return stored
    if isinstance(stored, (list, tuple)) and len(stored) == 2:
        start, end = stored
        if type(start) is int and type(end) is int and 0 < start <= end:
            return start, end
    # Older receipts did not checkpoint coverage. Backfill it once in the ledger.
    coverage = read_coverage(str(entry.get("output") or ""))
    entry["read_coverage"] = coverage
    return coverage


def _merged_spans(spans: Iterable[LineSpan]) -> list[LineSpan]:
    merged: list[LineSpan] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _missing_spans(old: Iterable[LineSpan], current: Iterable[LineSpan]) -> Iterable[LineSpan]:
    covered = _merged_spans(current)
    for start, end in _merged_spans(old):
        for lo, hi in covered:
            if hi < start:
                continue
            if lo > end:
                break
            if lo > start:
                yield start, lo - 1
            start = hi + 1
            if start > end:
                break
        if start <= end:
            yield start, end


def coverage_label(coverage: LineSpan | str) -> str:
    if isinstance(coverage, str):
        return coverage
    start, end = coverage
    return f"line {start}" if start == end else f"lines {start}-{end}"


def uncovered_read_coverage(
    stale_reads: list[dict[str, Any]], current_reads: list[dict[str, Any]],
) -> dict[str, list[str]]:
    old: dict[str, set[LineSpan | str]] = defaultdict(set)
    current: dict[str, set[LineSpan | str]] = defaultdict(set)
    for entry in stale_reads:
        old[entry["read_path"]].add(read_receipt_coverage(entry))
    for entry in current_reads:
        if entry["read_path"] in old:
            current[entry["read_path"]].add(read_receipt_coverage(entry))

    missing = {}
    for path, previous in old.items():
        fresh = current[path] - {_UNKNOWN_COVERAGE}
        gaps = _missing_spans(
            (item for item in previous if isinstance(item, tuple)),
            (item for item in fresh if isinstance(item, tuple)),
        )
        labels = [coverage_label(span) for span in gaps]
        labels.extend(sorted(item for item in previous - fresh if isinstance(item, str)))
        if labels:
            missing[path] = labels
    return missing
