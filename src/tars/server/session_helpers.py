from __future__ import annotations

import gzip
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from tars.modularity_guard import restore_persisted_question_answers
from tars.server.repository_context import apply_repository_context
from tars.server.turn_journal import ensure_turn_uids


def iter_session_export_json(export: dict[str, Any]) -> Iterable[str]:
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
    yield "{"
    for index, (key, value) in enumerate(export.items()):
        if index:
            yield ","
        yield encoder.encode(key)
        yield ":"
        yield from encoder.iterencode(value)
    yield "}"


def write_session_export_json_gzip(export: dict[str, Any], path: Path) -> None:
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=6) as handle:
        for chunk in iter_session_export_json(export):
            handle.write(chunk)


def _rehydrate_in_flight_chain(data: dict[str, Any]) -> None:
    """Rebuild `_turn_function_chain` from `_tool_evidence_by_turn` for a
    session that was killed mid-turn.

    The chain itself is not persisted (bodies are too big — see allowlist
    comment) but every entry IS saved under `_tool_evidence_by_turn[str(
    _current_turn_id)]` after each tool batch. On reload of a session
    where the worker is gone (`_turn_in_flight=True`) we rebuild the
    live chain pointer so the resume path in `tars.agentic.turn.restart_resume`
    can continue the agentic loop from the partial chain instead of
    starting from scratch.
    """
    if not data.get("_turn_in_flight"):
        return
    if data.get("_turn_function_chain"):
        return
    turn_id = data.get("_current_turn_id")
    if not isinstance(turn_id, int):
        return
    by_turn = data.get("_tool_evidence_by_turn") or {}
    if not isinstance(by_turn, dict):
        return
    chain = by_turn.get(str(turn_id))
    if isinstance(chain, list) and chain:
        data["_turn_function_chain"] = list(chain)


def normalize_loaded_session_defaults(
    data: dict[str, Any],
    *,
    session_id: str,
    default_user_id: str,
) -> bool:
    """Apply post-load session defaults and return whether persistence is needed."""
    needs_save = False
    if not data.get("session_id") or data["session_id"] != session_id:
        data["session_id"] = session_id
        needs_save = True
    data.setdefault("created_at", "")
    data.setdefault("updated_at", "")
    data.setdefault("title", "")
    data.setdefault("history", [])
    data.setdefault("pending_tool", None)
    data.setdefault("last_exception", "")
    data.setdefault("last_intent", "")
    data.setdefault("review_text", "")
    data.setdefault("main_objective", "")
    data.setdefault("current_objective", "")
    data.setdefault("_canonical_state_revision", 0)
    data.setdefault("_canonical_constraints", [])
    data.setdefault("_canonical_correction_transition", {})
    data.setdefault("_conversation_transition", {})
    data.setdefault("turns", [])
    if ensure_turn_uids(data):
        needs_save = True
    if restore_persisted_question_answers(data):
        needs_save = True
    data.setdefault("attachments", [])
    if not isinstance(data.get("user_id"), str) or not data.get("user_id", "").strip():
        data["user_id"] = default_user_id
        needs_save = True
    working_dir = data.get("working_dir")
    if isinstance(working_dir, str) and working_dir.strip():
        previous_repository_id = data.get("repository_id")
        canonical_working_dir = apply_repository_context(data, working_dir)
        if (
            canonical_working_dir != working_dir
            or previous_repository_id != data.get("repository_id")
        ):
            needs_save = True
    elif data.pop("repository_id", None) is not None:
        needs_save = True
    data.pop("task_runtime", None)
    data["last_agent"] = ""
    data["last_engine"] = ""
    if "_turn_counter" not in data:
        data["_turn_counter"] = sum(
            1 for m in data.get("history", []) if isinstance(m, dict) and m.get("role") == "user"
        )
    return needs_save
