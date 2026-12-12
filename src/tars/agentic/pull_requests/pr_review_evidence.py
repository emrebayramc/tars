"""Evidence-validity helpers shared by pull-request review execution."""

from __future__ import annotations

import json
import re
from pathlib import Path

_GREP_INLINE_PATH_RE = re.compile(r"^(?P<path>.+?):\d+(?::|\||-)")
_GREP_RESULT_LINE_RE = re.compile(r"^\d+(?::|\||-)")


def successful_tool_output(output: str) -> bool:
    """Return whether output is usable evidence for a tool-specific parser.

    Tool outputs are raw content, so a leading failure-looking string is not a
    reliable status signal: it can be legitimate Grep, Glob, or snapshot data.
    Callers must validate their own expected output structure.
    """
    return bool(output.strip())


def successful_source_read_output(output: str) -> bool:
    """Return whether a Read or FileOutline result contains source evidence.

    Unlike search results, source reads do not return raw file content at the
    beginning of the result: successful output is line-numbered or structured.
    A runtime failure receipt is therefore never usable source evidence.
    """
    stripped = output.lstrip()
    return bool(stripped) and not stripped.upper().startswith(
        ("ERROR:", "BLOCKED:", "TIMEOUT:", "EXIT CODE:", "DUPLICATE")
    )


def paths_from_json(value):
    paths = []

    def visit(item):
        if isinstance(item, dict):
            filename = item.get("filename") or item.get("path")
            if isinstance(filename, str) and filename.strip() and filename not in paths:
                paths.append(filename.strip())
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return paths


def entry_output(entry):
    artifact = entry.get("artifact_path")
    if int(entry.get("full_output_chars") or 0) and isinstance(artifact, str) and artifact:
        return Path(artifact).read_text(encoding="utf-8")
    return str(entry.get("output") or "")


def grep_paths(output):
    paths = []
    lines = output.splitlines()
    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if _GREP_RESULT_LINE_RE.match(line):
            continue
        match = _GREP_INLINE_PATH_RE.match(line)
        if match:
            path = match.group("path").strip()
        else:
            following = lines[index + 1].strip() if index + 1 < len(lines) else ""
            path = line if line and _GREP_RESULT_LINE_RE.match(following) else ""
        if path and path not in paths:
            paths.append(path)
        if len(paths) >= 8:
            break
    return paths


def glob_paths(output, base_path):
    base = Path(str(base_path or "."))
    paths = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("Result of glob ", "No files found.", "...")):
            continue
        candidate = Path(line)
        path = str(candidate if candidate.is_absolute() else base / candidate)
        if path not in paths:
            paths.append(path)
        if len(paths) >= 8:
            break
    return paths


def entry_args(entry):
    try:
        args = json.loads(str(entry.get("arguments_json") or "{}"))
    except (TypeError, ValueError):
        return {}
    return args if isinstance(args, dict) else {}
