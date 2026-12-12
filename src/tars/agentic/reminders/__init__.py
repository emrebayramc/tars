"""Inter-turn `<system_reminder>` injection.

Mirrors Cursor's harness pattern: between turns, the framework re-evaluates a
small set of cheap, deterministic provider functions and prepends matching
reminders to the system prompt. Reminders are EPHEMERAL — they are
re-computed every turn from `state` (and optionally `history`) and never
persisted into chat history.

Design constraints (intentional, copied from observed Cursor behaviour):
- Each provider is pure: `(state, history) -> str | None`. Empty/None means
  "no reminder this turn".
- Providers MUST be cheap (no I/O beyond memory dict lookups). Anything heavier
  belongs in a tool, not a reminder.
- Reminders are noise unless they fire rarely. Bias toward false-NEGATIVES;
  never spam.
- Adding a new reminder = adding one file under `reminders/` and one entry to
  `PROVIDERS`. Do NOT bloat existing providers.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tars.agentic.reminders import pending_todos, stale_in_progress

ReminderProvider = Callable[[dict[str, Any], list[dict[str, Any]] | None], str | None]

PROVIDERS: tuple[ReminderProvider, ...] = (
    pending_todos.provide,
    stale_in_progress.provide,
)


def build_reminders(
    state: dict[str, Any] | None,
    history: list[dict[str, Any]] | None = None,
) -> str:
    """Return the assembled `<system_reminder>` block for this turn (or '')."""
    state_dict = state or {}
    pieces: list[str] = []
    for provider in PROVIDERS:
        text = provider(state_dict, history)
        if text:
            pieces.append(text.strip())
    if not pieces:
        return ""
    body = "\n".join(pieces)
    return f"<system_reminder>\n{body}\n</system_reminder>"


__all__ = ["PROVIDERS", "ReminderProvider", "build_reminders"]
