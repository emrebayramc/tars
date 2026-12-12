from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any

from tars.server.chat_state import _new_state, _now_utc
from tars.server.session_store import load_session, save_session


class SlackSessionLoadError(RuntimeError):
    """The requested Slack session's saved state could not be loaded."""


class SlackSessionStore:
    def __init__(self, *, working_dir: str, mapping_path: Path):
        self._working_dir = working_dir
        self._mapping_path = mapping_path
        self._lock = threading.Lock()
        self._threads: dict[str, str]
        self._modes: dict[str, str]
        self._workspaces: dict[str, str]
        self._threads, self._modes, self._workspaces = self._load_mapping()

    @staticmethod
    def thread_key(*, team_id: str, channel_id: str, thread_ts: str) -> str:
        return f"{team_id or 'unknown-team'}:{channel_id}:{thread_ts}"

    def has_thread(self, key: str) -> bool:
        return self.thread_session_id(key) is not None

    def thread_session_id(self, key: str) -> str | None:
        with self._lock:
            return self._threads.get(key)

    def get_mode(self, *, key: str) -> str:
        with self._lock:
            return self._modes.get(key, "auto")

    def set_mode(self, *, key: str, mode: str) -> None:
        with self._lock:
            self._modes[key] = mode
            self._save_mapping_locked()

    def get_workspace_id(self, *, key: str) -> str | None:
        with self._lock:
            return self._workspaces.get(key)

    def set_workspace_id(
        self, *, key: str, workspace_id: str, reset_session: bool = True
    ) -> None:
        with self._lock:
            self._workspaces[key] = workspace_id
            if reset_session:
                self._threads.pop(key, None)
                self._modes.pop(key, None)
            self._save_mapping_locked()

    def get_or_create(self, *, key: str, user_id: str) -> tuple[str, dict[str, Any], bool]:
        with self._lock:
            session_id = self._threads.get(key)
            created = False
            if not session_id:
                session_id = f"slack-{uuid.uuid4().hex}"
                self._threads[key] = session_id
                self._modes.setdefault(key, "auto")
                self._save_mapping_locked()
                created = True

        if created:
            state = _new_state(
                working_dir=self._working_dir,
                user_id=f"slack:{user_id}" if user_id else "slack",
            )
            now = _now_utc()
            state["session_id"] = session_id
            state["created_at"] = now
            state["updated_at"] = now
            state["title"] = "Slack thread"
            save_session(working_dir=self._working_dir, session_id=session_id, state=state)
            return session_id, state, True

        state = load_session(working_dir=self._working_dir, session_id=session_id)
        return session_id, state, False

    def save_state(self, *, session_id: str, state: dict[str, Any]) -> None:
        save_session(working_dir=self._working_dir, session_id=session_id, state=state)

    def load_thread_session(self, *, key: str) -> dict[str, Any] | None:
        mapped = self.thread_session_id(key)
        return self.load_saved_session(session_id=mapped) if mapped else None

    def load_saved_session(self, *, session_id: str) -> dict[str, Any]:
        try:
            return load_session(working_dir=self._working_dir, session_id=session_id)
        except Exception as error:
            raise SlackSessionLoadError(
                f"Could not load the saved Slack session ({type(error).__name__})."
            ) from error

    def reset(self, *, key: str) -> bool:
        with self._lock:
            existed = key in self._threads
            if existed:
                self._threads.pop(key, None)
                self._modes.pop(key, None)
                self._save_mapping_locked()
            return existed

    def _load_mapping(self) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
        if not self._mapping_path.is_file():
            return {}, {}, {}
        raw = json.loads(self._mapping_path.read_text(encoding="utf-8"))
        threads = raw.get("threads", {}) if isinstance(raw, dict) else {}
        modes = raw.get("modes", {}) if isinstance(raw, dict) else {}
        workspaces = raw.get("workspaces", {}) if isinstance(raw, dict) else {}
        if not isinstance(threads, dict):
            threads = {}
        if not isinstance(modes, dict):
            modes = {}
        if not isinstance(workspaces, dict):
            workspaces = {}
        return (
            {str(key): str(value) for key, value in threads.items() if key and value},
            {str(key): str(value) for key, value in modes.items() if key and value},
            {str(key): str(value) for key, value in workspaces.items() if key and value},
        )

    def _save_mapping_locked(self) -> None:
        self._mapping_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "threads": self._threads,
            "modes": self._modes,
            "workspaces": self._workspaces,
        }
        tmp = self._mapping_path.with_suffix(self._mapping_path.suffix + f".{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._mapping_path)
