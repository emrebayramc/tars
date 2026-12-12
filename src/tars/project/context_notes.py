"""Project notes are scoped reference material, never user authorization."""
from __future__ import annotations

from typing import Any


def note_catalog(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": note["id"],
            "kind": note.get("kind", "unknown"),
            "scope": note.get("scope") or "unspecified",
            "status": note.get("status", "active"),
            "paths": (note.get("paths") or [])[:1],
        }
        for note in notes
        if isinstance(note, dict) and note.get("id")
    ]


def note_evidence(note: dict[str, Any]) -> dict[str, Any]:
    return {
        **note,
        "authority": "reference_only",
        "kind": note.get("kind", "unknown"),
        "scope": note.get("scope") or "unspecified",
        "source": note.get("source") or {"kind": "unknown"},
    }
