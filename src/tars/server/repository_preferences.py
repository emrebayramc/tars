"""Per-user repository choices for the session sidebar.

The sidebar derives its repository groups from the sessions that happen to
exist. Users additionally need to keep a repository visible before its first
chat, and to stop showing one they no longer care about.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any

from tars.server.session_store_helpers import sessions_dir

_STORE_ENV = "TARS_REPOSITORY_PREFERENCES_PATH"


def repository_preferences_path(*, working_dir: str) -> Path:
    configured = (os.environ.get(_STORE_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser()
    return sessions_dir(working_dir=working_dir).parent / ".tars" / "repository_preferences.json"


class RepositoryPreferencesStore:
    def __init__(self, *, working_dir: str) -> None:
        self.path = repository_preferences_path(working_dir=working_dir)
        self._lock = threading.RLock()

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"users": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"users": {}}
        if not isinstance(data, dict) or not isinstance(data.get("users"), dict):
            return {"users": {}}
        return data

    def _save_unlocked(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f".{secrets.token_hex(8)}.tmp")
        temporary.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.path)

    def _user_entry(self, data: dict[str, Any], user_id: str) -> dict[str, Any]:
        entry = data["users"].get(user_id)
        if not isinstance(entry, dict):
            entry = {}
        pinned = entry.get("pinned")
        hidden = entry.get("hidden")
        entry["pinned"] = (
            [item for item in pinned if isinstance(item, dict)] if isinstance(pinned, list) else []
        )
        entry["hidden"] = (
            [item for item in hidden if isinstance(item, str)] if isinstance(hidden, list) else []
        )
        return entry

    def get_for_user(self, user_id: str) -> dict[str, Any]:
        with self._lock:
            data = self._load_unlocked()
            entry = self._user_entry(data, user_id)
        return {"pinned": list(entry["pinned"]), "hidden": list(entry["hidden"])}

    def set_hidden(self, *, user_id: str, repository_id: str, hidden: bool) -> dict[str, Any]:
        with self._lock:
            data = self._load_unlocked()
            entry = self._user_entry(data, user_id)
            hidden_ids = [item for item in entry["hidden"] if item != repository_id]
            if hidden:
                hidden_ids.append(repository_id)
            entry["hidden"] = hidden_ids
            data["users"][user_id] = entry
            self._save_unlocked(data)
        return {"pinned": list(entry["pinned"]), "hidden": list(entry["hidden"])}

    def pin(self, *, user_id: str, repository_id: str, name: str, path: str) -> dict[str, Any]:
        with self._lock:
            data = self._load_unlocked()
            entry = self._user_entry(data, user_id)
            pinned = [item for item in entry["pinned"] if item.get("id") != repository_id]
            pinned.append({"id": repository_id, "name": name, "path": path})
            entry["pinned"] = pinned
            entry["hidden"] = [item for item in entry["hidden"] if item != repository_id]
            data["users"][user_id] = entry
            self._save_unlocked(data)
        return {"pinned": list(entry["pinned"]), "hidden": list(entry["hidden"])}

    def forget(self, *, user_id: str, repository_id: str) -> None:
        with self._lock:
            data = self._load_unlocked()
            entry = self._user_entry(data, user_id)
            entry["pinned"] = [item for item in entry["pinned"] if item.get("id") != repository_id]
            entry["hidden"] = [item for item in entry["hidden"] if item != repository_id]
            data["users"][user_id] = entry
            self._save_unlocked(data)

    def unpin(self, *, user_id: str, repository_id: str) -> dict[str, Any]:
        with self._lock:
            data = self._load_unlocked()
            entry = self._user_entry(data, user_id)
            entry["pinned"] = [item for item in entry["pinned"] if item.get("id") != repository_id]
            data["users"][user_id] = entry
            self._save_unlocked(data)
        return {"pinned": list(entry["pinned"]), "hidden": list(entry["hidden"])}
