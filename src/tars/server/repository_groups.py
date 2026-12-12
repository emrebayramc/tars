"""Repository groups shown in the session sidebar."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tars.server.repository_context import (
    canonical_repository_path,
    repository_display_name,
    repository_id_for_path,
)


def repository_entry(path: str) -> dict[str, Any] | None:
    canonical = canonical_repository_path(path)
    if canonical is None:
        return None
    return {
        "id": repository_id_for_path(canonical),
        "name": repository_display_name(canonical),
        "path": canonical,
    }


def _session_group(session: dict[str, Any]) -> dict[str, Any] | None:
    repository_id = str(session.get("repository_id") or "").strip()
    working_dir = str(session.get("working_dir") or "").strip()
    if not repository_id and not working_dir:
        return None
    name = str(session.get("repository_name") or "").strip() or Path(working_dir).name
    return {
        "id": repository_id or working_dir,
        "name": name or working_dir,
        "path": working_dir,
    }


def build_repository_groups(
    sessions: list[dict[str, Any]], preferences: dict[str, Any]
) -> list[dict[str, Any]]:
    """Merge repositories seen in sessions with the ones the user pinned."""
    hidden = {str(item) for item in preferences.get("hidden") or []}
    groups: dict[str, dict[str, Any]] = {}

    session_groups_by_path: dict[str, str] = {}
    for session in sessions:
        group = _session_group(session)
        if group is None:
            continue
        entry = groups.setdefault(
            group["id"],
            {**group, "session_count": 0, "pinned": False, "hidden": group["id"] in hidden},
        )
        entry["session_count"] += 1
        canonical_path = canonical_repository_path(group["path"])
        if canonical_path is not None:
            session_groups_by_path[canonical_path] = group["id"]

    for item in preferences.get("pinned") or []:
        pinned_id = str(item.get("id") or "").strip()
        if not pinned_id:
            continue
        pinned_path = str(item.get("path") or "")
        canonical_path = canonical_repository_path(pinned_path)
        repository_id = session_groups_by_path.get(canonical_path, pinned_id)
        entry = groups.setdefault(
            repository_id,
            {
                "id": repository_id,
                "name": str(item.get("name") or "").strip() or repository_id,
                "path": pinned_path,
                "session_count": 0,
                "hidden": repository_id in hidden or pinned_id in hidden,
            },
        )
        entry["pinned"] = True
        if repository_id != pinned_id:
            entry["name"] = str(item.get("name") or "").strip() or entry["name"]
            entry["path"] = pinned_path or entry["path"]
            entry["hidden"] = entry["hidden"] or pinned_id in hidden

    return sorted(groups.values(), key=lambda group: (group["name"].lower(), group["id"]))
