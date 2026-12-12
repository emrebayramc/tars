"""Lightweight symbol outline for source files (line numbers + names)."""

from __future__ import annotations

import re
from pathlib import Path

_MAX_OUTLINE_ENTRIES = 500

_BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svg",
    ".pdf", ".zip", ".gz", ".tar", ".bz2", ".7z", ".rar",
    ".exe", ".dll", ".so", ".dylib", ".o", ".a",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv",
    ".pyc", ".pyo", ".class", ".wasm",
})

# --- JavaScript / TypeScript ---
_RE_JS_EXPORT_DEFAULT_FN = re.compile(
    r"^\s*export\s+default\s+(?:async\s+)?function\s+(\w+)\b",
)
_RE_JS_EXPORT_FN = re.compile(
    r"^\s*export\s+(?:async\s+)?function\s+(\w+)\b",
)
_RE_JS_FN = re.compile(r"^\s*(?:async\s+)?function\s+(\w+)\s*\(")
_RE_JS_CLASS = re.compile(r"^\s*(?:export\s+)?class\s+(\w+)\b")
_RE_JS_EXPORT_CONST = re.compile(r"^\s*export\s+const\s+(\w+)\b")
_RE_JS_CONST = re.compile(r"^\s*const\s+(\w+)\s*=")

# --- Python ---
_RE_PY_CLASS = re.compile(r"^(\s*)class\s+(\w+)\b")
_RE_PY_DEF = re.compile(r"^(\s*)def\s+(\w+)\s*\(")
_RE_PY_ASYNC_DEF = re.compile(r"^(\s*)async\s+def\s+(\w+)\s*\(")

# --- Markdown ---
_RE_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")

# --- Rust / Go (light) ---
_RE_RUST_FN = re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)\s*\(")
_RE_GO_FUNC = re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?(\w+)\s*\(")


def _classify_js_ts_line(line: str) -> tuple[str, str] | None:
    m = _RE_JS_EXPORT_DEFAULT_FN.match(line)
    if m:
        return "function", m.group(1)
    m = _RE_JS_EXPORT_FN.match(line)
    if m:
        return "function", m.group(1)
    m = _RE_JS_FN.match(line)
    if m:
        return "function", m.group(1)
    m = _RE_JS_CLASS.match(line)
    if m:
        return "class", m.group(1)
    m = _RE_JS_EXPORT_CONST.match(line)
    if m:
        return "const", m.group(1)
    m = _RE_JS_CONST.match(line)
    if m:
        return "const", m.group(1)
    return None


def _classify_py_line(line: str) -> tuple[str, str] | None:
    m = _RE_PY_ASYNC_DEF.match(line)
    if m:
        return "async def", m.group(2)
    m = _RE_PY_DEF.match(line)
    if m:
        return "def", m.group(2)
    m = _RE_PY_CLASS.match(line)
    if m:
        return "class", m.group(2)
    return None


def _classify_md_line(line: str) -> tuple[str, str] | None:
    m = _RE_MD_HEADING.match(line)
    if m:
        level = len(m.group(1))
        title = m.group(2).strip()
        return f"h{level}", title[:120]
    return None


def _classify_rust_line(line: str) -> tuple[str, str] | None:
    m = _RE_RUST_FN.match(line)
    if m:
        return "fn", m.group(1)
    return None


def _classify_go_line(line: str) -> tuple[str, str] | None:
    m = _RE_GO_FUNC.match(line)
    if m:
        return "func", m.group(1)
    return None


def outline_lines_for_suffix(lines: list[str], suffix: str) -> list[tuple[int, str, str]]:
    """Return (1-based line number, kind, name) entries in file order."""
    suf = suffix.lower()
    out: list[tuple[int, str, str]] = []

    if suf in {".py", ".pyi"}:
        for i, line in enumerate(lines):
            hit = _classify_py_line(line)
            if hit:
                out.append((i + 1, hit[0], hit[1]))
        return out

    if suf in {".md", ".mdx"}:
        for i, line in enumerate(lines):
            hit = _classify_md_line(line)
            if hit:
                out.append((i + 1, hit[0], hit[1]))
        return out

    if suf == ".rs":
        for i, line in enumerate(lines):
            hit = _classify_rust_line(line)
            if hit:
                out.append((i + 1, hit[0], hit[1]))
        return out

    if suf == ".go":
        for i, line in enumerate(lines):
            hit = _classify_go_line(line)
            if hit:
                out.append((i + 1, hit[0], hit[1]))
        return out

    if suf in {
        ".js", ".jsx", ".mjs", ".cjs",
        ".ts", ".tsx", ".mts", ".cts",
    }:
        for i, line in enumerate(lines):
            hit = _classify_js_ts_line(line)
            if hit:
                out.append((i + 1, hit[0], hit[1]))
        return out

    return out


def format_outline(entries: list[tuple[int, str, str]], *, max_entries: int = _MAX_OUTLINE_ENTRIES) -> str:
    if not entries:
        return "(no outline entries — unsupported extension or empty file)"
    truncated = False
    if len(entries) > max_entries:
        entries = entries[:max_entries]
        truncated = True
    lines_out = [f"{num:6d}  [{kind}]  {name}" for num, kind, name in entries]
    body = "\n".join(lines_out)
    if truncated:
        body += f"\n\n…(outline truncated to {max_entries} entries)"
    return body


def build_file_outline(content: str, suffix: str) -> str:
    """Build a human-readable outline string for tool output."""
    lines = content.splitlines()
    entries = outline_lines_for_suffix(lines, suffix)
    return format_outline(entries)


def outline_file(path: Path) -> str:
    """Read a text file and return outline, or an ERROR: line."""
    if not path.exists():
        return f"ERROR: File not found: {path}"
    if path.is_dir():
        return f"ERROR: Path is a directory: {path}"
    if path.suffix.lower() in _BINARY_EXTENSIONS:
        size = path.stat().st_size
        return f"ERROR: Binary file ({path.suffix}, {size} bytes). Cannot outline: {path}"
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"ERROR: Cannot read file: {exc}"
    return build_file_outline(content, path.suffix)
