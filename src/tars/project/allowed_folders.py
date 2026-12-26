"""Folders outside a project that a user always allows TARS to change.

Storage: `~/.tars/allowed_folders.json`, a JSON object of user id to folders. An entry can also be one file.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

_lock = threading.Lock()


def _store_path() -> Path:
    return Path.home() / ".tars" / "allowed_folders.json"


def _load() -> dict[str, list[str]]:
    path = _store_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _save(folders: dict[str, list[str]]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(path.name + ".tmp")
    draft.write_text(json.dumps(folders, indent=2) + "\n", encoding="utf-8")
    os.replace(draft, path)


def allowed_folders(user_id: str) -> list[str]:
    with _lock:
        return _load().get(user_id, [])


def allow_folders(user_id: str, folders: list[str]) -> None:
    with _lock:
        saved = _load()
        _save({**saved, user_id: sorted({*saved.get(user_id, []), *folders})})


def remove_allowed_folder(user_id: str, folder: str) -> None:
    with _lock:
        saved = _load()
        _save({**saved, user_id: [entry for entry in saved.get(user_id, []) if entry != folder]})
