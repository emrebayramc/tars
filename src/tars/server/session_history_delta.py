"""Send only new chat messages when the IDE already has the prefix.

Every session click and every IDE reopen used to ship the whole `history`
array across the extension-to-backend hop and then re-render it message by
message. For a long session on a remote/staging backend that is the dominant
cost of "I clicked a session and it froze". The IDE already holds the transcript
it rendered last time, so the backend only needs to prove the IDE's prefix is
still current and hand back what was appended since.

Contract:
- The IDE stores, per session, ``(history_length N, fingerprint FP)`` where
  ``FP == history_fingerprint(history, N)`` from the previous response.
- On the next request it sends both back as ``known_history_length`` /
  ``known_history_fingerprint``.
- The backend recomputes the fingerprint of *its* history prefix of length N.
  A match means the IDE's copy is a true prefix, so only ``history[N:]`` is
  returned (``history_mode="append"``). Any mismatch — a truncating interrupt,
  an edited question card, an import, a brand-new machine with no cache — falls
  back to the full history (``history_mode="replace"``).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from tars.server.session_view import session_history_view


def _stable_extras(value: Any) -> str:
    """Deterministic rendering of a message's `extras`.

    Answering a question card rewrites `message["extras"]` in place while
    `role`, `content`, and `turn_id` stay identical (see
    `question_answers.commit_question_answers`). Hashing only the visible text
    would report that prefix as unchanged and leave the IDE rendering a stale,
    still-unanswered question card forever.
    """
    if not value:
        return ""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def history_fingerprint(history: list[Any], upto: int) -> str:
    hasher = hashlib.sha1()
    for entry in history[:upto]:
        if isinstance(entry, dict):
            role = entry.get("role", "")
            content = entry.get("content", "")
            turn_id = entry.get("turn_id", "")
            extras = _stable_extras(entry.get("extras"))
        else:
            role, content, turn_id, extras = "", str(entry), "", ""
        for part in (role, content, turn_id, extras):
            hasher.update(str(part).encode("utf-8", "replace"))
            hasher.update(b"\x00")
        hasher.update(b"\x01")
    return hasher.hexdigest()


def _coerce_known_length(raw: Any) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def build_history_sync(
    history: list[Any] | None,
    *,
    known_length: Any,
    known_fingerprint: Any,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Response fields describing the whole history or just its new tail."""
    # Fingerprint the same view the client caches, not export-only diagnostics.
    # Existing raw-history caches mismatch once and receive a fresh projection.
    full = session_history_view(history if isinstance(history, list) else [], state=state)
    total = len(full)
    full_fingerprint = history_fingerprint(full, total)
    known_len = _coerce_known_length(known_length)

    can_append = (
        known_len > 0
        and known_len <= total
        and isinstance(known_fingerprint, str)
        and known_fingerprint == history_fingerprint(full, known_len)
    )
    if can_append:
        return {
            "history": [],
            "history_delta": full[known_len:],
            "history_mode": "append",
            "history_length": total,
            "history_fingerprint": full_fingerprint,
        }
    return {
        "history": full,
        "history_mode": "replace",
        "history_length": total,
        "history_fingerprint": full_fingerprint,
    }
