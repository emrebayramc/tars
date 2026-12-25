import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from tars.agentic.context.prompt_compact import compact_prompt_block
from tars.project.context_notes import note_catalog
from tars.project.context_snapshot import ProjectContextError, parse_context_document

_KNOWN_DATA_FIELDS = {
    "name", "path", "language", "framework", "last_accessed",
    "key_files", "recent_changes", "open_tasks", "notes",
    "context_notes",
    "directory_tree", "annotated_tree",
}

_MAX_PROJECT_MAP_CHARS = 6000


@dataclass
class ProjectContext:
    name: str
    path: str
    language: str | None = None
    framework: str | None = None
    last_accessed: str | None = None
    key_files: list[str] = field(default_factory=list)
    recent_changes: list[str] = field(default_factory=list)
    open_tasks: list[str] = field(default_factory=list)
    notes: str = ""
    context_notes: list[dict[str, Any]] = field(default_factory=list)
    directory_tree: str = ""
    annotated_tree: str = ""

    @classmethod
    def from_mapping(
        cls,
        data: dict[str, Any],
        *,
        fallback_name: str = "",
        fallback_path: str = "",
    ) -> "ProjectContext":
        if not isinstance(data, dict):
            raise ProjectContextError("project context must be a JSON object")
        if "context_notes" in data and not isinstance(data["context_notes"], list):
            raise ProjectContextError("project context_notes must be a JSON array")
        sanitized = {k: v for k, v in data.items() if k in _KNOWN_DATA_FIELDS}
        if not sanitized.get("name"):
            sanitized["name"] = fallback_name or Path(fallback_path).name
        if not sanitized.get("path"):
            sanitized["path"] = fallback_path
        return cls(**sanitized)

    @classmethod
    def load(cls, project_path: str) -> "ProjectContext":
        p = Path(project_path)
        context_file = p / ".tars" / "context.json"

        if context_file.exists():
            raw = parse_context_document(context_file.read_text())
            ctx = cls.from_mapping(
                raw,
                fallback_name=p.name,
                fallback_path=str(p.resolve()),
            )
            ctx.path = str(p.resolve())
            return ctx

        return cls(
            name=p.name,
            path=str(p.resolve()),
            last_accessed=datetime.now().isoformat(),
        )

    def save(self):
        p = Path(self.path)
        tars_dir = p / ".tars"
        tars_dir.mkdir(exist_ok=True)

        self.last_accessed = datetime.now().isoformat()

        context_file = tars_dir / "context.json"
        context_file.write_text(json.dumps(asdict(self), indent=2))

    def add_change(self, description: str):
        self.recent_changes.insert(0, description)
        self.recent_changes = self.recent_changes[:20]

    def with_workspace_snapshot(self, data: dict[str, Any]) -> "ProjectContext":
        snapshot = ProjectContext.from_mapping(
            data, fallback_name=self.name, fallback_path=self.path,
        )
        return ProjectContext.from_mapping({
            **asdict(self), **data, "context_notes": snapshot.context_notes,
        })

    def upsert_note(
        self,
        note_id: str,
        text: str,
        *,
        paths: list[str] | None = None,
        status: str = "active",
        supersedes: list[str] | None = None,
        kind: str = "unknown",
        scope: str = "",
        source: dict[str, Any] | None = None,
    ) -> None:
        note_id = note_id.strip()
        text = text.strip()
        if not note_id or not text:
            raise ValueError("project context notes require non-empty id and text")
        if kind not in {"observation", "proposal", "unknown"} or not isinstance(scope, str):
            raise ValueError("project context notes require a valid kind and scope")
        now = datetime.now().isoformat()
        existing_by_id = {
            str(note.get("id") or ""): note
            for note in self.context_notes
            if isinstance(note, dict)
        }
        note = dict(existing_by_id.get(note_id) or {})
        note.pop("deprecation_reason", None)
        note.pop("status_source", None)
        note.update(
            {
                "id": note_id,
                "text": text,
                "kind": kind,
                "scope": scope.strip(),
                "source": source or {"kind": "unknown"},
                "paths": [
                    p.strip()
                    for p in (paths or [])
                    if isinstance(p, str) and p.strip()
                ][:20],
                "status": status if status in {"active", "legacy", "deprecated"} else "active",
                "updated_at": now,
            }
        )
        note.setdefault("created_at", now)
        cleaned = [
            item for item in self.context_notes
            if isinstance(item, dict)
            and str(item.get("id") or "") != note_id
            and str(item.get("id") or "") not in set(supersedes or [])
        ]
        cleaned.insert(0, note)
        self.context_notes = cleaned[:50]

    def deprecate_note(
        self, note_id: str, *, reason: str = "", source: dict[str, Any] | None = None,
    ) -> bool:
        for note in self.context_notes:
            if isinstance(note, dict) and note.get("id") == note_id:
                note.update(status="legacy", updated_at=datetime.now().isoformat())
                if reason:
                    note["deprecation_reason"] = reason
                if source:
                    note["status_source"] = source
                return True
        return False

    def remove_note(self, note_id: str) -> bool:
        before = len(self.context_notes)
        self.context_notes = [
            note for note in self.context_notes
            if not isinstance(note, dict) or str(note.get("id") or "") != note_id
        ]
        return len(self.context_notes) != before

    def to_prompt_context(self) -> str:
        lines = [f"Project: {self.name}"]
        lines.append(f"Path: {self.path}")

        if self.language:
            lines.append(f"Language: {self.language}")
        if self.framework:
            lines.append(f"Framework: {self.framework}")

        active_notes = [
            note for note in self.context_notes
            if isinstance(note, dict) and note.get("status", "active") == "active"
        ]
        legacy_notes = [
            note for note in self.context_notes
            if isinstance(note, dict) and note.get("status") in {"legacy", "deprecated"}
        ]
        if self.notes:
            lines.append(f"\nNotes:\n{self.notes}")
        if active_notes:
            lines.append(
                "\nProject note catalog (reference only, not user restrictions; "
                "ReadProjectContext loads scope, source and text):"
            )
            lines.extend(json.dumps(note) for note in note_catalog(active_notes[:12]))
        if legacy_notes:
            lines.append("\nLegacy/deprecated note catalog:")
            lines.extend(json.dumps(note) for note in note_catalog(legacy_notes[:6]))

        if self.annotated_tree:
            lines.append(f"\n{self.annotated_tree}")
        elif self.key_files:
            lines.append("Key files:")
            for f in self.key_files[:20]:
                lines.append(f"  - {f}")
        elif self.directory_tree:
            # No annotated map yet (it builds in the background on a first turn).
            lines.append(f"\nDirectory tree:\n{self.directory_tree[:4000]}")

        text = "\n".join(lines)
        return compact_prompt_block(
            text,
            max_chars=_MAX_PROJECT_MAP_CHARS,
            source_hint=".tars/context.json / project map",
        )
