"""Context-size policy: summarize threshold and review escalation to the coding model."""

from __future__ import annotations

import os
from typing import Any

from tars.agentic.model.model_routing import _model_coding, _model_light

_DEFAULT_CONTEXT_SUMMARIZE_AT_CHARS = 500_000
_DEFAULT_REVIEW_ESCALATION_CHARS = 120_000


def context_summarize_at_chars() -> int:
    raw = (os.environ.get("TARS_CONTEXT_SUMMARIZE_AT_CHARS") or "").strip()
    if raw.isdigit():
        return max(0, int(raw))
    return _DEFAULT_CONTEXT_SUMMARIZE_AT_CHARS


def review_escalation_chars() -> int:
    raw = (os.environ.get("TARS_REVIEW_ESCALATION_CHARS") or "").strip()
    if raw.isdigit():
        return max(0, int(raw))
    return _DEFAULT_REVIEW_ESCALATION_CHARS


def cost_policy(state: dict[str, Any]) -> dict[str, Any]:
    policy = state.get("_cost_policy")
    if not isinstance(policy, dict):
        policy = {}
        state["_cost_policy"] = policy
    policy.setdefault("warnings_emitted", [])
    return policy


def _emit_warning_once(state: dict[str, Any], key: str, message: str) -> list[str]:
    policy = cost_policy(state)
    emitted = policy.setdefault("warnings_emitted", [])
    if key in emitted:
        return []
    emitted.append(key)
    pending = policy.setdefault("pending_user_warnings", [])
    if message not in pending:
        pending.append(message)
    return [message]


def _review_needs_coding_model(
    state: dict[str, Any],
    model: str,
    total_chars: int | None,
) -> bool:
    """True when a PR/code-review turn has grown big enough to deserve the coding model.

    A review starts on the light model so cheap gathering (`gh pr view`, `gh pr diff`)
    is not billed at coding-model rates. Once the gathered material shows the PR is
    big or complex, the judgement half of the review needs the stronger model, so the
    per-iteration policy hook flips the model for the rest of the turn.
    """
    if not state.get("_review_task"):
        return False
    if not isinstance(total_chars, int):
        return False
    threshold = review_escalation_chars()
    if threshold <= 0 or total_chars < threshold:
        return False
    return (model or "").strip() == _model_light().strip()


def apply_model_policy(
    state: dict[str, Any],
    model: str,
    *,
    total_chars: int | None = None,
) -> tuple[str, list[str]]:
    warnings: list[str] = []
    coding = _model_coding()
    out = model

    if _review_needs_coding_model(state, out, total_chars):
        threshold = review_escalation_chars()
        out = coding
        warnings.extend(
            _emit_warning_once(
                state,
                "review_escalation",
                (
                    f"Review scope passed {threshold // 1000}k characters of context; "
                    "switching to the coding model for the rest of this review."
                ),
            )
        )

    return out, warnings


def consume_pending_warnings(state: dict[str, Any]) -> list[str]:
    policy = cost_policy(state)
    pending = policy.pop("pending_user_warnings", [])
    if not isinstance(pending, list):
        return []
    return [str(item) for item in pending if str(item).strip()]
