import os
import subprocess
from pathlib import Path

import pathspec

_EXCLUDE_DIRS = frozenset({
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__",
    ".tars", ".tars_memory",
    "dist", "build", ".next", ".nuxt", "target", "vendor",
    ".mypy_cache", ".ruff_cache", ".pytest_cache",
    "coverage", ".coverage", "htmlcov", ".tox", ".eggs",
})

_CODE_EXTENSIONS = frozenset({
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".java", ".kt", ".kts", ".go", ".rs", ".rb", ".php", ".swift",
    ".scala", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh",
    ".cs", ".fs", ".fsi", ".fsx", ".sh", ".bash", ".zsh", ".fish", ".ps1",
    ".sql", ".proto", ".graphql", ".gql", ".html", ".htm", ".css", ".scss", ".less",
    ".vue", ".svelte", ".xml", ".xsd", ".xsl", ".yaml", ".yml", ".toml", ".ini",
    ".cfg", ".conf", ".json", ".jsonc",
})

_CODE_FILENAMES = frozenset({
    "Dockerfile", "Makefile", "CMakeLists.txt", "BUILD",
    "WORKSPACE", "BUCK", "Jenkinsfile", "Vagrantfile",
})

_MAX_FILE_SIZE = 512 * 1024


def _is_code_path(rel_path: str) -> bool:
    path = Path(rel_path)
    return path.name in _CODE_FILENAMES or path.suffix.lower() in _CODE_EXTENSIONS


def _load_ignore_spec(root: Path, filename: str) -> pathspec.PathSpec | None:
    ignore_path = root / filename
    if not ignore_path.is_file():
        return None
    patterns = ignore_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return pathspec.PathSpec.from_lines("gitwildmatch", patterns)


def _is_ignored(rel_path: str, *specs: pathspec.PathSpec | None) -> bool:
    return any(spec and spec.match_file(rel_path) for spec in specs)


def discover_files(project_dir: str) -> list[tuple[str, str, float, int]]:
    """Return (abs_path, rel_path, mtime, size) for all indexable files."""
    root = Path(project_dir)
    tarsignore_spec = _load_ignore_spec(root, ".tarsignore")

    rel_paths: list[str] | None = None
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=str(root),
            check=False,
            capture_output=True,
        )
        if proc.returncode == 0:
            rel_paths = [
                item.decode("utf-8", errors="replace")
                for item in proc.stdout.split(b"\0")
                if item
            ]
    except OSError:
        rel_paths = None

    files: list[tuple[str, str, float, int]] = []
    if rel_paths is not None:
        for rel_str in rel_paths:
            rel_path = Path(rel_str)
            if rel_path.is_absolute() or rel_str.startswith("../"):
                continue
            if any(part in _EXCLUDE_DIRS for part in rel_path.parts):
                continue
            if rel_path.name.endswith((".min.js", ".min.css")):
                continue
            if not _is_code_path(rel_str) or _is_ignored(rel_str, tarsignore_spec):
                continue

            fpath = root / rel_path
            try:
                st = fpath.stat()
            except OSError:
                continue
            if not fpath.is_file() or st.st_size > _MAX_FILE_SIZE or st.st_size == 0:
                continue
            files.append((str(fpath), rel_str, st.st_mtime, st.st_size))
        return files

    gitignore_spec = _load_ignore_spec(root, ".gitignore")
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [
            name for name in dirnames
            if name not in _EXCLUDE_DIRS and not name.startswith(".")
        ]

        for filename in filenames:
            fpath = Path(dirpath) / filename
            rel_str = fpath.relative_to(root).as_posix()

            if filename.endswith((".min.js", ".min.css")):
                continue
            if not _is_code_path(rel_str):
                continue
            if _is_ignored(rel_str, gitignore_spec, tarsignore_spec):
                continue

            try:
                st = fpath.stat()
            except OSError:
                continue
            if st.st_size > _MAX_FILE_SIZE or st.st_size == 0:
                continue
            files.append((str(fpath), rel_str, st.st_mtime, st.st_size))

    return files
