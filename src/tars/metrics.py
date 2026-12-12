import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tars.turn_status import TURN_OUTCOME_STATUSES, TurnOutcomeStatus

_log = logging.getLogger("tars.metrics")


@dataclass
class _Histogram:
    values: list[float] = field(default_factory=list)

    def record(self, v: float) -> None:
        self.values.append(v)

    def count(self) -> int:
        return len(self.values)

    def p50(self) -> float:
        if not self.values:
            return 0.0
        s = sorted(self.values)
        return s[len(s) // 2]

    def p95(self) -> float:
        if not self.values:
            return 0.0
        s = sorted(self.values)
        idx = int(len(s) * 0.95)
        return s[min(idx, len(s) - 1)]

    def mean(self) -> float:
        if not self.values:
            return 0.0
        return sum(self.values) / len(self.values)

    def snapshot(self) -> dict[str, Any]:
        return {
            "count": self.count(),
            "p50": round(self.p50(), 2),
            "p95": round(self.p95(), 2),
            "mean": round(self.mean(), 2),
        }


class MetricsCollector:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started_at = time.time()

        self.turn_total = 0
        self.turn_success = 0
        self.turn_empty = 0
        self.turn_outcomes: dict[str, int] = {}

        self.turn_latency = _Histogram()

        self.memory_hits = 0
        self.memory_misses = 0
        self.facts_injected = _Histogram()
        self.vector_injected = _Histogram()
        self.consolidation_count = 0
        self.facts_total = 0

    def inc_turn(self, *, success: bool, empty: bool = False) -> None:
        with self._lock:
            self.turn_total += 1
            if success:
                self.turn_success += 1
            if empty:
                self.turn_empty += 1

    def record_turn_outcome(self, status: TurnOutcomeStatus) -> None:
        if status not in TURN_OUTCOME_STATUSES:
            raise ValueError(f"unknown turn outcome: {status!r}")
        with self._lock:
            self.turn_outcomes[status] = self.turn_outcomes.get(status, 0) + 1

    def record_turn_latency(self, seconds: float) -> None:
        with self._lock:
            self.turn_latency.record(seconds)

    def record_memory_injection(self, *, facts: int, vector: int) -> None:
        with self._lock:
            if facts > 0 or vector > 0:
                self.memory_hits += 1
            else:
                self.memory_misses += 1
            self.facts_injected.record(facts)
            self.vector_injected.record(vector)

    def record_consolidation(self, facts_produced: int) -> None:
        with self._lock:
            self.consolidation_count += 1
            self.facts_total += facts_produced

    def snapshot(self) -> dict[str, Any]:
        from tars.server.server_logging import dropped_log_records

        with self._lock:
            uptime = time.time() - self._started_at
            turn_success_rate = (self.turn_success / self.turn_total * 100) if self.turn_total else 0
            turn_empty_rate = (self.turn_empty / self.turn_total * 100) if self.turn_total else 0

            memory_total = self.memory_hits + self.memory_misses
            memory_hit_rate = (self.memory_hits / memory_total * 100) if memory_total else 0

            return {
                "uptime_seconds": round(uptime, 1),
                "turn": {
                    "total": self.turn_total,
                    "success_rate": round(turn_success_rate, 1),
                    "empty_output_rate": round(turn_empty_rate, 1),
                    "outcomes": dict(self.turn_outcomes),
                    "outcome_basis": "reported_request_status_not_artifact_verification",
                },
                "latency": {
                    "turn": self.turn_latency.snapshot(),
                },
                "logging": {"dropped_records": dropped_log_records()},
                "memory": {
                    "hit_rate": round(memory_hit_rate, 1),
                    "hits": self.memory_hits,
                    "misses": self.memory_misses,
                    "facts_per_injection": self.facts_injected.snapshot(),
                    "vector_per_injection": self.vector_injected.snapshot(),
                    "consolidations": self.consolidation_count,
                    "facts_produced_total": self.facts_total,
                },
            }

    def save(self, working_dir: str) -> None:
        d = Path(working_dir) / ".tars"
        d.mkdir(parents=True, exist_ok=True)
        p = d / "metrics.json"
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.snapshot(), indent=2), encoding="utf-8")
        tmp.replace(p)
        _log.debug("metrics saved to %s", p)

    def load(self, working_dir: str) -> None:
        p = Path(working_dir) / ".tars" / "metrics.json"
        if not p.exists():
            return
        data = json.loads(p.read_text(encoding="utf-8"))
        with self._lock:
            t = data.get("turn", {})
            self.turn_total = t.get("total", 0)
            self.turn_success = int(t.get("total", 0) * t.get("success_rate", 0) / 100) if t.get("total") else 0
            self.turn_empty = int(t.get("total", 0) * t.get("empty_output_rate", 0) / 100) if t.get("total") else 0
            self.turn_outcomes = dict(t.get("outcomes") or {})

            m = data.get("memory", {})
            self.memory_hits = m.get("hits", 0)
            self.memory_misses = m.get("misses", 0)
            self.consolidation_count = m.get("consolidations", 0)
            self.facts_total = m.get("facts_produced_total", 0)
        _log.info("metrics loaded from %s", p)


_global: MetricsCollector | None = None
_global_lock = threading.Lock()


def get_metrics() -> MetricsCollector:
    global _global
    with _global_lock:
        if _global is None:
            _global = MetricsCollector()
        return _global
