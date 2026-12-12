import logging
import os

from tars.memory.store import FactStore

_log = logging.getLogger("tars.memory.retrieval")
_MAX_FACTS_IN_CONTEXT = 15
_MAX_VECTOR_RESULTS = 5


def _vector_enabled() -> bool:
    return os.environ.get("TARS_VECTOR_MEMORY", "").lower() in ("1", "true", "yes")


def _vector_recall(working_dir: str, query: str) -> list[dict]:
    from tars.memory.vector import open_vector_memory
    vm = open_vector_memory(working_dir)
    return vm.recall(query, limit=_MAX_VECTOR_RESULTS)


def retrieve_context(fact_store: FactStore, query: str, *, working_dir: str = "") -> str:
    pinned = fact_store.pinned()
    relevant = fact_store.search(query, limit=_MAX_FACTS_IN_CONTEXT) if query.strip() else []

    seen_ids: set[int] = set()
    facts = []

    for f in pinned:
        if f.id not in seen_ids:
            facts.append(f)
            seen_ids.add(f.id)

    for f in relevant:
        if f.id not in seen_ids and len(facts) < _MAX_FACTS_IN_CONTEXT:
            facts.append(f)
            seen_ids.add(f.id)

    vector_results: list[dict] = []
    if _vector_enabled() and working_dir and query.strip():
        vector_results = _vector_recall(working_dir, query)

    if not facts and not vector_results:
        from tars.metrics import get_metrics
        get_metrics().record_memory_injection(facts=0, vector=0)
        return ""

    lines = ["=== TARS MEMORY ==="]
    for f in facts:
        pin_marker = " [pinned]" if f.pinned else ""
        lines.append(f"- {f.key}: {f.value}{pin_marker}")

    if vector_results:
        lines.append("")
        lines.append("Semantic recall:")
        for r in vector_results:
            lines.append(f"- [{r['key']}] {r['text']}")

    from tars.metrics import get_metrics
    get_metrics().record_memory_injection(facts=len(facts), vector=len(vector_results))
    _log.info("injecting %d facts + %d vector results", len(facts), len(vector_results))
    return "\n".join(lines)
