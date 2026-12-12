"""Search tool helpers for the agentic loop."""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from pathlib import Path

_CATCHALL_INCLUDE_RE = re.compile(r"^\*\*?(?:/\*)?$")
_GREP_RESULT_CHAR_CAP = int(os.environ.get("TARS_GREP_RESULT_MAX_CHARS", "12000"))
_GREP_MATCH_LINE_CHAR_CAP = 400
_GLOB_RESULT_CAP = 200


def _resolve_path(path: str, cwd: str) -> str:
    p = Path(path)
    if p.is_absolute():
        return str(p)
    return str(Path(cwd) / p)


def _is_too_broad_path(resolved: str, cwd: str) -> bool:
    rp = Path(resolved).resolve()
    cwd_p = Path(cwd).resolve()
    if rp == cwd_p:
        return False
    try:
        cwd_p.relative_to(rp)
        return True
    except ValueError:
        return False


def _grep_max_top_level_pipes() -> int:
    return int(os.environ.get("TARS_GREP_MAX_TOP_LEVEL_PIPES", "8"))


def _grep_top_level_pipe_count(pattern: str) -> int:
    """Count `|` outside character classes as a rough alternation proxy."""
    in_class = False
    escaped = False
    count = 0
    for c in pattern:
        if escaped:
            escaped = False
            continue
        if c == "\\":
            escaped = True
            continue
        if in_class:
            if c == "]":
                in_class = False
            continue
        if c == "[":
            in_class = True
            continue
        if c == "|":
            count += 1
    return count


def _clip_grep_output(out: str, *, cap: int = _GREP_RESULT_CHAR_CAP) -> str:
    if cap <= 0:
        return out
    out = "\n".join(
        line if len(line) <= _GREP_MATCH_LINE_CHAR_CAP else (
            f"{line[:_GREP_MATCH_LINE_CHAR_CAP].rstrip()}..."
            f" ({len(line)} chars; Read the file for the full line)"
        )
        for line in out.splitlines()
    )
    if len(out) <= cap:
        return out
    # Headings survive even when one generated-data line consumes the content budget.
    paths = [line for line in out.splitlines() if line and not re.match(r"^\d+:", line)]
    inventory = "\n".join(dict.fromkeys(paths))
    inventory_cap = min(cap // 3, 2000)
    if len(inventory) > inventory_cap:
        inventory = inventory[:inventory_cap].rsplit("\n", 1)[0] + "\n... more matching paths"
    prefix = (
        "Matching paths (start with the relevant file or smallest source subtree):\n"
        f"{inventory}\n\n"
    ) if inventory else ""
    clipped = out[:max(0, cap - len(prefix))].rstrip()
    return (
        f"{prefix}{clipped}\n... grep output truncated at {cap} chars "
        "(search a listed file/subtree; use FileOutline then bounded Read for source discovery)"
    )


def _python_grep_fallback(
    pattern: str,
    resolved: str,
    cwd: str,
    include: str | None,
) -> str:
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return f"ERROR: invalid regex pattern: {exc}"

    base = Path(resolved)
    if base.is_file():
        files = [base]
    else:
        files = [p for p in base.rglob("*") if p.is_file()]

    if include:
        files = [p for p in files if fnmatch.fnmatch(p.name, include)]

    hits: list[tuple[str, int, str]] = []
    for file_path in files:
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            for match in regex.finditer(line):
                rel = os.path.relpath(file_path, cwd)
                hits.append((rel, line_no, match.group() or "[empty match]"))
                if len(hits) >= 50:
                    break
            if len(hits) >= 50:
                break
        if len(hits) >= 50:
            break

    if not hits:
        return "No matches found."

    grouped: dict[str, list[tuple[int, str]]] = {}
    for rel, line_no, line in hits:
        grouped.setdefault(rel, []).append((line_no, line))

    lines: list[str] = []
    for rel, entries in grouped.items():
        lines.append(rel)
        for line_no, line in entries:
            lines.append(f"{line_no}:{line}")
    body = _clip_grep_output("\n".join(lines))
    return f'<workspace_result workspace_path="{cwd}">\n{body}\n</workspace_result>'


def _exec_grep(pattern: str, cwd: str, path: str | None, include: str | None) -> str:
    resolved = _resolve_path(path, cwd) if path else cwd
    if _is_too_broad_path(resolved, cwd):
        return (
            f"BLOCKED: search path '{resolved}' is too broad — it contains the entire workspace "
            "and would scan thousands of unrelated files. Use a path inside the project "
            f"(e.g. '{cwd}' or a subdirectory) and narrow with include if needed."
        )
    if include and _CATCHALL_INCLUDE_RE.match(include.strip()):
        return (
            f"BLOCKED: include pattern '{include}' matches all files and provides no filtering. "
            "Specify a real extension filter like '*.py', '*.{js,ts}', or '*.{md,txt}'."
        )

    pipe_n = _grep_top_level_pipe_count(pattern)
    max_pipes = _grep_max_top_level_pipes()
    if pipe_n > max_pipes:
        return (
            f"BLOCKED: grep pattern has {pipe_n} top-level `|` alternations (max {max_pipes}). "
            "Use fewer OR terms, run multiple grep calls, or search one symbol at a time."
        )

    rel_search = os.path.relpath(resolved, cwd) if resolved != cwd else "."
    cmd = [
        "rg", "--heading", "--line-number", "--only-matching", "--max-count", "50",
    ]
    if include:
        cmd.extend(["--glob", include])
    cmd.append(pattern)
    cmd.append(rel_search)

    try:
        p = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        return _python_grep_fallback(pattern, resolved, cwd, include)
    except subprocess.TimeoutExpired:
        return "TIMEOUT: grep timed out after 10s. Use a more specific path or include filter."
    out = (p.stdout or "").rstrip()
    if p.returncode == 0 and not out:
        zero_width_cmd = [
            "rg", "--heading", "--line-number", "--max-count", "50",
            "--max-columns", "400", "--max-columns-preview",
        ]
        if include:
            zero_width_cmd.extend(["--glob", include])
        zero_width_cmd.extend([pattern, rel_search])
        try:
            p = subprocess.run(
                zero_width_cmd, cwd=cwd, capture_output=True, text=True,
                timeout=10, check=False,
            )
        except subprocess.TimeoutExpired:
            return "TIMEOUT: grep timed out after 10s. Use a more specific path or include filter."
        out = (p.stdout or "").rstrip()
    if not out:
        return "No matches found."
    body = _clip_grep_output(out)
    return f'<workspace_result workspace_path="{cwd}">\n{body}\n</workspace_result>'


def _exec_glob(pattern: str, cwd: str, path: str | None) -> str:
    resolved = _resolve_path(path, cwd) if path else cwd
    if _is_too_broad_path(resolved, cwd):
        return (
            f"BLOCKED: glob path '{resolved}' is too broad — it contains the entire workspace. "
            "Use a path inside the project directory."
        )
    base = Path(resolved)
    all_matches = sorted(base.glob(pattern))
    total = len(all_matches)
    if total == 0:
        return "No files found."
    body = "\n".join(str(m.relative_to(base)) for m in all_matches[:_GLOB_RESULT_CAP])
    header = f"Result of glob '{pattern}' (total {total} files):"
    if total > _GLOB_RESULT_CAP:
        return (
            f"{header}\n{body}\n... {total - _GLOB_RESULT_CAP} more files ... "
            "(Do a more specific search if needed)"
        )
    return f"{header}\n{body}"
