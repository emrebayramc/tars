"""Global free-form user rules.

Inlines a single block of free-form instructions into every turn. The file
belongs to the server's operator: in multi-user mode every user's turns read
it, and only admins may change it through the API.
These are distinct from workspace `.tars/rules.md`: they apply across every
project a user works in. Typical contents are persistent style preferences
such as "modularity first", "never use fallbacks", and "imports always on top".

Storage: `~/.tars/user_rules.md`. Override with `$TARS_USER_RULES_FILE`.
A flat markdown file (not directory) because the user-rules concept is a
single free-form blob, not a structured ruleset.

Bounded to `_MAX_USER_RULES_CHARS` to keep the prompt envelope small.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

_log = logging.getLogger(__name__)

_MAX_USER_RULES_CHARS = 8000


def user_rules_path() -> Path:
    override = os.environ.get("TARS_USER_RULES_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".tars" / "user_rules.md"


def load_user_rules() -> str:
    path = user_rules_path()
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if not text:
        return ""
    truncated = text[:_MAX_USER_RULES_CHARS]
    _log.info("loaded user rules from %s (%d chars)", path, len(truncated))
    return truncated


def save_user_rules(text: str) -> Path:
    path = user_rules_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (text or "").strip()
    path.write_text(body + ("\n" if body else ""), encoding="utf-8")
    _log.info("saved user rules to %s (%d chars)", path, len(body))
    return path


def format_user_rules_block(text: str) -> str:
    if not text:
        return ""
    return (
        "\n<user_rules priority='HIGHEST'>\n"
        "These are global rules set by the user that apply across every "
        "workspace. Treat them as binding personal preferences for tone, "
        "style, and constraints — they override generic defaults.\n\n"
        f"{text}\n"
        "</user_rules>\n"
    )
