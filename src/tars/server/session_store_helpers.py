"""Session path and export normalization helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from tars.agentic.usage.execution_budget import filter_legacy_execution_budget_questions
from tars.server.auth import DEFAULT_LEGACY_USER_ID, LOCAL_USER_ID


def drop_legacy_question_extras(entry: Any) -> None:
    if not isinstance(entry, dict):
        return
    extras = entry.get("extras")
    if not isinstance(extras, dict):
        return
    if "questions" not in extras:
        return
    questions = filter_legacy_execution_budget_questions(extras.get("questions"))
    if questions:
        extras["questions"] = questions
        return
    extras.pop("questions", None)
    extras.pop("questions_preamble", None)
    if not extras:
        entry.pop("extras", None)


def drop_legacy_question_cards(state: dict[str, Any]) -> None:
    for key in ("history", "turns"):
        entries = state.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            drop_legacy_question_extras(entry)


def sessions_dir(*, working_dir: str) -> Path:
    base = Path(working_dir).resolve()
    return (base / (os.environ.get("TARS_UI_SESSIONS_DIR") or ".tars_sessions")).resolve()


def session_path(*, working_dir: str, session_id: str) -> Path:
    safe = "".join(ch for ch in session_id if ch.isalnum() or ch in {"-", "_"})
    if not safe:
        raise RuntimeError("Invalid session id")
    root = os.path.realpath(str(sessions_dir(working_dir=working_dir)))
    candidate = os.path.realpath(os.path.join(root, f"{safe}.json"))
    if not candidate.startswith(root + os.sep):
        raise RuntimeError("Invalid session id")
    return Path(candidate)


def default_legacy_user_id() -> str:
    override = (os.environ.get("TARS_DEFAULT_USER_ID") or "").strip()
    if override:
        return override
    has_auth = bool((os.environ.get("TARS_USER_KEYS") or "").strip()) or bool(
        (os.environ.get("TARS_API_KEY") or "").strip()
    )
    return DEFAULT_LEGACY_USER_ID if has_auth else LOCAL_USER_ID
