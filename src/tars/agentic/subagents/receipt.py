"""Honest, bounded sub-agent handoffs at an exhausted segment."""

from __future__ import annotations

import json
import time
from typing import Any

from tars.agentic.evidence.invocation_output import credential_redacted_output
from tars.agentic.subagents.checkpoint import IncompleteTask
from tars.agentic.subagents.evidence_context import source_exchanges
from tars.agentic.subagents.progress import progress_context


def bounded_receipt(
    *, label: str, reason: str, transcript: list[dict[str, Any]], last_content: str,
    child: dict | None = None,
) -> str:
    facts = [
        f"Exchange {exchange} ({transcript[exchange * 2 - 1]['name']}): "
        + credential_redacted_output(str(transcript[exchange * 2].get("output", "")))[:1200]
        for exchange in source_exchanges(transcript)[-4:]
    ]
    fact_text = "\n".join(f"- {fact}" for fact in facts) or "- No tool result was recorded."
    unknown = last_content.strip()[:8000] or "No model summary was produced."
    return (
        f"{label} sub-agent bounded handoff ({reason}).\n"
        f"WORKING STATE (evidence-linked model interpretation):\n"
        f"{json.dumps(progress_context(child or {}), ensure_ascii=False)}\n"
        f"OBSERVED ACTIVITY:\n{json.dumps((child or {}).get('_subagent_activity'))}\n"
        f"Provider failure: {json.dumps((child or {}).get('_subagent_provider_failure'))}\n"
        f"FACTS (tool transcript):\n{fact_text}\n"
        f"UNVALIDATED/UNKNOWN: {unknown}\n"
        "Commit and changed files: not independently verified; inspect the task worktree.\n"
        "Validation: only the tool receipts above are evidence, not a success claim.\n"
        "Unfinished obligations: inspect the transcript and continue if needed."
    )


def checkpoint_handoff(
    *, label: str, reason: str, saved: dict, max_cumulative_iterations: int,
    resume_kwargs: dict,
) -> IncompleteTask:
    """Keep the resumable closure and its evidence-linked handoff together."""
    blocked = (
        "Cumulative iteration allowance exhausted."
        if saved["iterations"] >= max_cumulative_iterations
        else "Cumulative runtime allowance exhausted."
        if time.monotonic() >= saved["deadline"] else ""
    )
    saved["continuation_error"] = blocked

    def resume(decision, resume_scope=None):
        from tars.agentic.subagents.runner import run_loop

        state = resume_kwargs.get("state")
        scope = resume_scope if resume_scope is not None else (
            (state.get("_current_turn_id"), state.get("_turn_token"))
            if state is not None else None
        )
        return run_loop(**{
            **resume_kwargs, "checkpoint": saved, "continuation": decision,
            "turn_id": scope[0] if scope is not None else resume_kwargs.get("turn_id"),
            "turn_scope": scope,
        })

    return IncompleteTask(
        bounded_receipt(
            label=label, reason=reason, transcript=saved["transcript"],
            last_content=saved["summary"], child=saved["child"],
        ),
        resume, saved["iterations"], continuation_error=blocked,
        accepts_decision=True, accepts_scope=True, transcript=saved["transcript"],
    )
