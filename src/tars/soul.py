import logging
import os
from pathlib import Path

_log = logging.getLogger("tars.soul")

_DEFAULT_SOUL = (
    "You are TARS, an AI coding assistant.\n"
    "Be direct, concise, and technical. Skip pleasantries.\n"
    "When you make changes, explain what you did and why.\n"
)


def _soul_search_paths(working_dir: str) -> list[Path]:
    paths = []
    project = Path(working_dir) / ".tars" / "SOUL.md"
    paths.append(project)
    global_path = Path(os.path.expanduser("~")) / ".tars" / "SOUL.md"
    paths.append(global_path)
    return paths


def load_soul(*, working_dir: str) -> str:
    for path in _soul_search_paths(working_dir):
        if path.exists():
            content = path.read_text(encoding="utf-8").strip()
            if content:
                _log.info("loaded SOUL.md from %s (%d chars)", path, len(content))
                return content
    return _DEFAULT_SOUL
