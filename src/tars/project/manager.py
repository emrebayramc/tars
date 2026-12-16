import json
import logging
import os
from pathlib import Path

from tars.project.context import ProjectContext
from tars.project.discovery import discover_project

_log = logging.getLogger("tars.project")


def _looks_like_path(value: str) -> bool:
    return (
        value.startswith((".", "~"))
        or os.sep in value
        or (bool(os.altsep) and os.altsep in value)
    )


class ProjectManager:
    def __init__(self, config_dir: str | None = None):
        self.config_dir = Path(config_dir or Path.home() / ".tars")
        self.config_dir.mkdir(exist_ok=True)
        self.projects_file = self.config_dir / "projects.json"
        self.current_file = self.config_dir / "current.json"
        self._projects: dict[str, str] = self._load_projects()
        self._current: ProjectContext | None = None
        self._load_current()

    def _load_projects(self) -> dict[str, str]:
        if self.projects_file.exists():
            return json.loads(self.projects_file.read_text())
        return {}

    def _save_projects(self):
        self.projects_file.write_text(json.dumps(self._projects, indent=2))

    def _load_current(self) -> None:
        if not self.current_file.exists():
            return
        data = json.loads(self.current_file.read_text())
        path = data.get("path")
        if not isinstance(path, str) or not path.strip():
            raise RuntimeError("Invalid ~/.tars/current.json (missing path)")
        p = Path(path).expanduser().resolve()
        if not p.exists():
            _log.warning("Current project path no longer exists: %s; select a project to continue", p)
            return
        tars_dir = p / ".tars"
        self._current = ProjectContext.load(str(p)) if tars_dir.exists() else discover_project(str(p))
        self._current.save()

    def _save_current(self) -> None:
        if not self._current:
            return
        self.current_file.write_text(
            json.dumps({"name": self._current.name, "path": self._current.path}, indent=2)
        )

    def list_projects(self) -> list[tuple[str, str]]:
        return list(self._projects.items())

    def register_project(self, name: str, path: str):
        resolved = str(Path(path).resolve())
        self._projects[name] = resolved
        self._save_projects()

    def _locate(self, name: str) -> Path | None:
        if name in self._projects:
            return Path(self._projects[name]).resolve()

        as_path = Path(name).expanduser().resolve()
        if as_path.is_dir():
            return as_path
        if _looks_like_path(name):
            return None

        home = Path.home()
        search_dirs = [
            home,
            home / "projects",
            home / "repos",
            home / "code",
            home / "dev",
            home / "src",
            home / "workspace",
            home / "Documents",
            home / "Desktop",
        ]
        for parent in search_dirs:
            candidate = parent / name
            if candidate.is_dir():
                _log.info("auto-discovered project '%s' at %s", name, candidate)
                return candidate

        for parent in search_dirs:
            if not parent.is_dir():
                continue
            try:
                children = list(parent.iterdir())
            except PermissionError:
                _log.debug("skipping %s (permission denied)", parent)
                continue
            for child in children:
                if child.is_dir() and child.name.lower() == name.lower():
                    _log.info("auto-discovered project '%s' (case-insensitive) at %s", name, child)
                    return child

        return None

    def switch_project(self, name_or_path: str) -> ProjectContext:
        if self._current:
            self._current.save()

        p = self._locate(name_or_path)
        if not p or not p.exists():
            if _looks_like_path(name_or_path):
                resolved = Path(name_or_path).expanduser().resolve()
                raise ValueError(
                    f"Project directory '{resolved}' does not exist. "
                    f"Create it first (mkdir -p {resolved}) or run: "
                    f"tars project create {resolved.name} --path {resolved}"
                )
            raise ValueError(
                f"Project '{name_or_path}' not found. "
                f"Searched registered projects and common directories under ~. "
                f"Register it with: tars project add {name_or_path} /path/to/{name_or_path}"
            )

        tars_dir = p / ".tars"
        if tars_dir.exists():
            self._current = ProjectContext.load(str(p))
            if not (tars_dir / "context.json").exists():
                self._current.save()
        else:
            self._current = discover_project(str(p))
            self._current.save()

        if self._current.name not in self._projects:
            self.register_project(self._current.name, str(p))
            _log.info("auto-registered project '%s' at %s", self._current.name, p)

        self._save_current()
        return self._current

    def create_project(self, name: str, path: str | None = None) -> ProjectContext:
        if path:
            p = Path(path).resolve()
        else:
            default_dir = Path.home() / "projects"
            default_dir.mkdir(exist_ok=True)
            p = default_dir / name

        p.mkdir(parents=True, exist_ok=True)

        context = ProjectContext(name=name, path=str(p))
        context.save()

        self.register_project(name, str(p))
        self._current = context
        self._save_current()

        return context

    @property
    def current(self) -> ProjectContext | None:
        return self._current
