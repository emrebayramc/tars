"""Resumable subagent checkpoints retain evidence without serializing transport objects."""

from collections.abc import Callable


class StaleContinuationError(RuntimeError):
    """The approving turn changed before a continuation could be consumed."""


class IncompleteTask(str):
    """A printable handoff with an explicit continuation, never a completion receipt."""

    def __new__(
        cls,
        summary: str,
        resume: Callable[..., str],
        iterations: int,
        *,
        continuation_error: str = "",
        accepts_decision: bool = False,
        accepts_scope: bool = False,
        transcript: list[dict] | None = None,
    ):
        result = super().__new__(cls, summary)
        result.resume = resume
        result.iterations = iterations
        result.continuation_error = continuation_error
        result.accepts_decision = accepts_decision
        result.accepts_scope = accepts_scope
        result.transcript = list(transcript) if transcript is not None else None
        return result


def admission_error(iterations: int, decision: dict | None) -> str:
    if not isinstance(decision, dict):
        return "Continuation requires checkpoint_iterations, concrete progress, and remaining_work."
    if (
        type(decision.get("checkpoint_iterations")) is not int
        or decision["checkpoint_iterations"] != iterations
    ):
        return "Continuation decision is stale or has no exact checkpoint iteration count."
    for key in ("progress", "remaining_work"):
        value = decision.get(key)
        if not isinstance(value, str) or not value.strip():
            return f"Continuation requires non-empty {key}."
    return ""
