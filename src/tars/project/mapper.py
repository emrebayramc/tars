import copy
import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tars import model_provider
from tars.agentic.model.model_catalog import default_model
from tars.llm_utils import (
    assistant_completion_text,
    completion_kwargs_for_model,
    sampling_kwargs_for_model,
)
from tars.project.context import ProjectContext

_log = logging.getLogger("tars.project.mapper")

_STALE_DAYS = 2
_CONFIG_FILES = [
    "pyproject.toml",
    "package.json",
    "Makefile",
    "Dockerfile",
    "docker-compose.yml",
    "requirements.txt",
    "setup.py",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    ".env.example",
]
_MAX_TREE_DEPTH = 4
_MAX_README_CHARS = 3000

_PROJECT_MAP_FAILURES = (
    model_provider.exceptions.APIConnectionError,
    model_provider.exceptions.APIError,
    model_provider.exceptions.InternalServerError,
    model_provider.exceptions.RateLimitError,
    model_provider.exceptions.ServiceUnavailableError,
    json.JSONDecodeError,
    ValueError,
)


def _model_name() -> str:
    return (os.environ.get("TARS_MEMORY_MODEL") or "").strip() or default_model()


def _directory_tree(root: Path, max_depth: int = _MAX_TREE_DEPTH) -> str:
    lines: list[str] = []

    def _walk(directory: Path, depth: int, prefix: str) -> None:
        if depth > max_depth:
            return
        entries = sorted(directory.iterdir(), key=lambda e: (not e.is_dir(), e.name))
        dirs = [e for e in entries if e.is_dir() and not e.name.startswith(".") and e.name not in {
            "node_modules", "__pycache__", ".git", "venv", ".venv", "dist", "build", ".tox",
            ".mypy_cache", ".pytest_cache", ".ruff_cache", "target", ".next", ".nuxt",
        }]
        files = [e for e in entries if e.is_file() and not e.name.startswith(".")]
        for f in files[:20]:
            lines.append(f"{prefix}{f.name}")
        if len(files) > 20:
            lines.append(f"{prefix}... ({len(files) - 20} more files)")
        for d in dirs[:15]:
            lines.append(f"{prefix}{d.name}/")
            _walk(d, depth + 1, prefix + "  ")
        if len(dirs) > 15:
            lines.append(f"{prefix}... ({len(dirs) - 15} more dirs)")

    _walk(root, 0, "")
    return "\n".join(lines)


def _read_config_snippets(root: Path) -> str:
    snippets: list[str] = []
    for name in _CONFIG_FILES:
        p = root / name
        if p.exists() and p.is_file():
            content = p.read_text(encoding="utf-8", errors="replace")[:1500]
            snippets.append(f"--- {name} ---\n{content}")
    return "\n".join(snippets)


def _read_readme(root: Path) -> str:
    for name in ("README.md", "readme.md", "README.rst", "README.txt", "README"):
        p = root / name
        if p.exists() and p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")[:_MAX_README_CHARS]
    return ""


def _is_stale(ctx: ProjectContext) -> bool:
    if not ctx.last_accessed:
        return True
    if not ctx.key_files and not ctx.language:
        return True
    accessed = datetime.fromisoformat(ctx.last_accessed)
    if accessed.tzinfo is None:
        accessed = accessed.replace(tzinfo=UTC)
    now = datetime.now(UTC)
    return (now - accessed).days > _STALE_DAYS


def _extract_prompt(tree: str, readme: str, configs: str) -> str:
    return (
        "You are a project analyzer. Given the directory tree, README, and config files below, "
        "produce a structured JSON analysis.\n"
        "Output ONLY valid JSON with these fields:\n"
        "{\n"
        '  "language": "primary language(s)",\n'
        '  "framework": "main framework(s) or null",\n'
        '  "notes": "compact durable project notes: architecture, routing, conventions, '
        'legacy pitfalls",\n'
        '  "annotated_tree": "compact annotated directory tree (see format below)",\n'
        '  "key_files": ["15 most important file/directory paths"]\n'
        "}\n\n"
        "ANNOTATED TREE FORMAT:\n"
        "Produce a COMPACT tree showing only important directories and files.\n"
        "Annotate each with a short purpose label after ' — '.\n"
        "Prioritize: entry points, core business logic, API endpoints, models/schemas,\n"
        "services, commands, UI components, config, deployment.\n"
        "Skip: individual test files, migrations, static assets, build artifacts, cache dirs,\n"
        "evaluation scripts, __init__.py files.\n"
        "Group related files with wildcards when appropriate (e.g. azureml_*.py).\n"
        "Max 40 lines.\n\n"
        "Example annotated_tree output:\n"
        "src/\n"
        "  api/\n"
        "    routes/              — REST API endpoint definitions\n"
        "    middleware/          — Auth, logging, error handling\n"
        "  services/             — Core business logic\n"
        "    payments.py         — Payment processing service\n"
        "  models/               — Database models/schemas\n"
        "frontend/\n"
        "  components/           — React UI components\n"
        "  pages/                — Page-level routing\n"
        "config/                 — App configuration\n"
        "Dockerfile              — Container build\n\n"
        f"=== DIRECTORY TREE ===\n{tree}\n\n"
        f"=== README ===\n{readme or '(none)'}\n\n"
        f"=== CONFIG FILES ===\n{configs or '(none)'}\n"
    )


def _needs_rebuild(ctx: ProjectContext, force: bool) -> bool:
    if force:
        return True
    if not ctx.annotated_tree:
        return True
    return _is_stale(ctx)


def project_map_llm_built(ctx: ProjectContext) -> bool:
    return bool(getattr(ctx, "_project_map_llm_built", False))


def _mark_project_map_llm_built(ctx: ProjectContext, built: bool) -> None:
    setattr(ctx, "_project_map_llm_built", built)


def _complete_project_map(
    kwargs: dict[str, Any],
    *,
    working_dir: str,
    fallback: Callable[[], ProjectContext | None],
    state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return LLM project-map JSON, or fall back because the map is optional."""
    try:
        resp = model_provider.completion(**kwargs)
    except _PROJECT_MAP_FAILURES as exc:
        _log.warning(
            "project map LLM build failed for %s; continuing with cached/raw context: %s",
            working_dir,
            exc,
            exc_info=True,
        )
        fallback_ctx = fallback()
        if fallback_ctx is not None:
            _mark_project_map_llm_built(fallback_ctx, False)
        return None
    if state is not None:
        from tars.agentic.usage._usage import record_usage

        record_usage(
            state, model=kwargs["model"], usage=getattr(resp, "usage", None),
            category="auxiliary",
        )
    try:
        content = assistant_completion_text(resp.choices[0].message).strip()
        data = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError("project map response was not a JSON object")
        return data
    except _PROJECT_MAP_FAILURES as exc:
        _log.warning(
            "project map LLM build failed for %s; continuing with cached/raw context: %s",
            working_dir,
            exc,
            exc_info=True,
        )
        fallback_ctx = fallback()
        if fallback_ctx is not None:
            _mark_project_map_llm_built(fallback_ctx, False)
        return None


def build_project_map(
    working_dir: str, *, force: bool = False, state: dict[str, Any] | None = None,
    background: bool = False,
) -> ProjectContext:
    root = Path(working_dir)
    ctx = ProjectContext.load(working_dir)

    if not _needs_rebuild(ctx, force):
        _log.debug("project map up-to-date for %s", working_dir)
        return ctx

    _log.info("building project map for %s", working_dir)

    tree = _directory_tree(root)
    ctx.directory_tree = tree[:6000]
    if not tree:
        # Nothing to analyze; the next turn maps whatever this one creates.
        ctx.notes = "The workspace has no files yet."
        return ctx
    readme = _read_readme(root)
    configs = _read_config_snippets(root)

    if background and _map_in_background():
        _start_background_map(working_dir, copy.deepcopy(ctx), tree, readme, configs, state)
        return ctx
    return _annotate_project_map(working_dir, ctx, tree, readme, configs, state)


# The annotated map is optional context. Waiting for it on a repository's
# first turn, or whenever the map goes stale, delayed the agent's first step by
# a whole model call; the turn now starts on the raw tree and later turns use
# the saved map. run_turn waits for unfinished builds before it returns, so
# their usage is still recorded for the turn that started them.
_BACKGROUND_MAPS: dict[str, tuple[threading.Thread, int]] = {}
_BACKGROUND_LOCK = threading.Lock()


def _map_in_background() -> bool:
    return os.environ.get("TARS_PROJECT_MAP_SYNC", "").strip().lower() not in {"1", "true", "yes"}


def _start_background_map(working_dir, ctx, tree, readme, configs, state) -> None:
    with _BACKGROUND_LOCK:
        running = _BACKGROUND_MAPS.get(working_dir)
        if running is not None and running[0].is_alive():
            return
        thread = threading.Thread(
            target=_annotate_project_map, name="tars-project-map", daemon=True,
            args=(working_dir, ctx, tree, readme, configs, state),
        )
        _BACKGROUND_MAPS[working_dir] = (thread, id(state))
        thread.start()


def wait_for_background_project_maps(state: dict[str, Any] | None, timeout: float = 120.0) -> None:
    """Join the project-map builds this state started, so their usage is recorded."""
    with _BACKGROUND_LOCK:
        pending = [(wd, t) for wd, (t, owner) in _BACKGROUND_MAPS.items() if owner == id(state)]
    for working_dir, thread in pending:
        thread.join(timeout)
        if not thread.is_alive():
            with _BACKGROUND_LOCK:
                if _BACKGROUND_MAPS.get(working_dir, (None,))[0] is thread:
                    _BACKGROUND_MAPS.pop(working_dir, None)


def _annotate_project_map(working_dir, ctx, tree, readme, configs, state) -> ProjectContext:
    model = _model_name()
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": _extract_prompt(tree, readme, configs)}],
        **sampling_kwargs_for_model(model, temperature=0.2),
        "response_format": {"type": "json_object"},
        "drop_params": True,
        **completion_kwargs_for_model(
            model,
            short_output_tokens=1500,
            reasoning_completion_tokens=4096,
        ),
    }

    data = _complete_project_map(
        kwargs,
        working_dir=working_dir,
        fallback=lambda: ctx,
        state=state,
    )
    if data is None:
        return ctx

    ctx.language = data.get("language") or ctx.language
    ctx.framework = data.get("framework") or ctx.framework
    ctx.notes = data.get("notes") or ctx.notes
    ctx.annotated_tree = (data.get("annotated_tree") or "")[:4000]
    ctx.key_files = (data.get("key_files") or ctx.key_files)[:30]
    _mark_project_map_llm_built(ctx, True)
    ctx.save()

    _log.info(
        "project map built: lang=%s framework=%s tree=%d chars key_files=%d",
        ctx.language, ctx.framework, len(ctx.annotated_tree), len(ctx.key_files),
    )
    return ctx


def build_project_map_from_workspace_files(
    workspace_files: dict[str, str],
    working_dir: str,
    *,
    state: dict[str, Any] | None = None,
) -> ProjectContext | None:
    """Build a ProjectContext from the file tree in workspace_files.

    Used when the working_dir doesn't exist on the backend server (remote scenario).
    Returns None if workspace_files has no __file_tree__ entry.
    """
    tree = (workspace_files.get("__file_tree__") or "").strip()
    if not tree:
        return None

    name = Path(working_dir).name
    ctx = ProjectContext(name=name, path=working_dir)
    ctx.directory_tree = tree[:6000]

    _log.info("building project map from workspace_files tree for %s", working_dir)

    model = _model_name()
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": _extract_prompt(tree, "", "")}],
        **sampling_kwargs_for_model(model, temperature=0.2),
        "response_format": {"type": "json_object"},
        "drop_params": True,
        **completion_kwargs_for_model(
            model,
            short_output_tokens=1500,
            reasoning_completion_tokens=4096,
        ),
    }

    data = _complete_project_map(
        kwargs,
        working_dir=working_dir,
        fallback=lambda: ctx,
        state=state,
    )
    if data is None:
        return ctx

    ctx.language = data.get("language") or ctx.language
    ctx.framework = data.get("framework") or ctx.framework
    ctx.notes = data.get("notes") or ctx.notes
    ctx.annotated_tree = (data.get("annotated_tree") or "")[:4000]
    ctx.key_files = (data.get("key_files") or [])[:30]
    _mark_project_map_llm_built(ctx, True)

    _log.info(
        "remote project map built: lang=%s framework=%s tree=%d chars key_files=%d",
        ctx.language, ctx.framework, len(ctx.annotated_tree), len(ctx.key_files),
    )
    return ctx


def capture_project_knowledge(
    working_dir: str,
    claude_output: str,
    tool_touched_paths: list[str] | None = None,
    *,
    state: dict[str, Any] | None = None,
    turn_id: int | None = None,
) -> None:
    if len(claude_output.strip()) < 50 and not tool_touched_paths:
        return

    root = Path(working_dir).expanduser()
    if not root.is_dir():
        _log.info(
            "capture_project_knowledge: skipping (working_dir %s not present on server fs)",
            working_dir,
        )
        return

    ctx = ProjectContext.load(str(root))

    tool_paths_text = ""
    if tool_touched_paths:
        unique = sorted(set(tool_touched_paths))[:40]
        tool_paths_text = "\n=== FILES TOUCHED BY TOOLS THIS TURN ===\n" + "\n".join(unique) + "\n"

    model = _model_name()
    prompt = (
        "You are a project knowledge extractor. Given the assistant's output and the files "
        "touched by tools, extract NEW structural knowledge.\n"
        "Output ONLY valid JSON:\n"
        "{\n"
        '  "tree_patches": "lines to ADD to the annotated tree (same format: path — purpose)",\n'
        '  "facts": [{"key": "short_id", "value": "concise fact"}],\n'
        '  "context_notes": [{"id": "stable_id", "text": "durable repo context", '
        '"paths": ["optional/path.py"], "status": "active|legacy"}]\n'
        "}\n"
        "tree_patches: new annotated tree lines for directories/files discovered this turn "
        "that are NOT already in the current annotated tree. Same format as the tree.\n"
        "facts: project-structural insights (e.g. 'training jobs use Docker image from ACR').\n"
        "context_notes: durable facts that future turns should see immediately. Mark "
        "replaced/stale facts as legacy.\n"
        "Only extract genuinely useful structural knowledge. Skip routine operations.\n"
        "If nothing new: {\"tree_patches\": \"\", \"facts\": [], \"context_notes\": []}\n"
        f"\n=== CURRENT PROJECT MAP ===\n{ctx.to_prompt_context()}\n"
        f"{tool_paths_text}"
        f"\n=== ASSISTANT OUTPUT ===\n{claude_output[:2000]}\n"
    )

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        **sampling_kwargs_for_model(model, temperature=0.2),
        "response_format": {"type": "json_object"},
        "drop_params": True,
        **completion_kwargs_for_model(
            model,
            short_output_tokens=800,
            reasoning_completion_tokens=2048,
        ),
    }

    resp = model_provider.completion(**kwargs)
    if state is not None:
        from tars.agentic.usage._usage import record_usage

        record_usage(
            state, model=model, usage=getattr(resp, "usage", None),
            category="auxiliary", turn_id=turn_id,
        )
    content = assistant_completion_text(resp.choices[0].message).strip()
    data = json.loads(content)

    tree_patches = (data.get("tree_patches") or "").strip()
    changed = False
    if tree_patches:
        if ctx.annotated_tree:
            combined = ctx.annotated_tree.rstrip() + "\n" + tree_patches
            ctx.annotated_tree = combined[:4000]
        else:
            ctx.annotated_tree = tree_patches[:4000]
        changed = True

    facts = data.get("facts") or []
    fact_count = 0
    if facts:
        from tars.memory.store import open_fact_store
        fs = open_fact_store(str(root))
        for fact in facts:
            key = (fact.get("key") or "").strip().lower().replace(" ", "_")
            value = (fact.get("value") or "").strip()
            if key and value:
                fs.upsert(key, value, source="project_knowledge")
                fact_count += 1
        fs.close()
        changed = True

    notes = data.get("context_notes") or []
    note_count = 0
    for note in notes:
        if not isinstance(note, dict):
            continue
        note_id = str(note.get("id") or "").strip().lower().replace(" ", "_")
        text = str(note.get("text") or "").strip()
        paths = note.get("paths") if isinstance(note.get("paths"), list) else []
        status = str(note.get("status") or "active").strip().lower()
        if note_id and text:
            ctx.upsert_note(note_id, text, paths=paths, status=status)
            note_count += 1
            changed = True

    if changed:
        ctx.save()
        _log.info(
            "captured project knowledge: tree_patch=%d chars, %d facts, %d context notes",
            len(tree_patches), fact_count, note_count,
        )
