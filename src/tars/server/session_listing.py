"""Cached session-list metadata and repository-scoped selection."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from tars.server.auth import DEFAULT_LEGACY_USER_ID, LOCAL_USER_ID
from tars.server.repository_context import (
    canonical_repository_path,
    repository_display_name,
    repository_id_for_path,
    resolved_workspace_path,
)
from tars.server.repository_identities import identity_generation
from tars.server.session_view import project_attachments
from tars.server.turn_journal import ensure_turn_uids

_log = logging.getLogger(__name__)

_LISTING_SESSIONS_DIR = ".tars_sessions"


def _sessions_dir(*, working_dir: str) -> Path:
    base = Path(working_dir).resolve()
    return (base / (os.environ.get("TARS_UI_SESSIONS_DIR") or _LISTING_SESSIONS_DIR)).resolve()


def _default_legacy_user_id() -> str:
    override = (os.environ.get("TARS_DEFAULT_USER_ID") or "").strip()
    if override:
        return override
    has_auth = bool((os.environ.get("TARS_USER_KEYS") or "").strip()) or bool(
        (os.environ.get("TARS_API_KEY") or "").strip()
    )
    return DEFAULT_LEGACY_USER_ID if has_auth else LOCAL_USER_ID


_list_cache_lock = threading.Lock()
_list_cache: dict[str, tuple[float, list[dict[str, str]]]] = {}
_LIST_CACHE_TTL = 2.0

_meta_cache_lock = threading.Lock()
_meta_cache: dict[str, tuple[float, int, dict[str, str] | None]] = {}

# What was said in each chat, read when it is first searched.
_messages_cache: dict[str, tuple[float, int, list[str]]] = {}

_LISTING_SIDECAR_VERSION = 2
_LISTING_SIDECAR_UNAVAILABLE: Any = object()


def session_listing_sidecar_path(session_file: Path) -> Path:
    return session_file.with_suffix(".listing")


def session_display_title(state: dict[str, Any]) -> str:
    title = state.get("title")
    if isinstance(title, str) and title.strip():
        return title
    history = state.get("history")
    if isinstance(history, list):
        for message in history:
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                return content.strip().splitlines()[0].strip()[:80]
    return "New chat" if state.get("_session_model") else "Untitled"


def _listing_base_from_state(state: dict[str, Any], fallback_id: str) -> dict[str, str] | None:
    """Header fields the sidebar needs, with no repository-identity resolution.

    Identity fields are derived separately because they depend on the mutable
    identity generation; keeping them out of the cached base is what lets an
    identity change avoid re-reading every session body.
    """
    history = state.get("history")
    if not isinstance(history, list) or (not history and not state.get("_session_model")):
        return None
    session_wd = state.get("working_dir")
    raw_owner = state.get("user_id")
    return {
        "id": str(state.get("session_id") or fallback_id),
        "title": session_display_title(state),
        "updated_at": str(state.get("updated_at") or ""),
        "session_wd": session_wd.strip() if isinstance(session_wd, str) else "",
        "raw_owner": raw_owner.strip() if isinstance(raw_owner, str) else "",
    }


def _read_listing_sidecar(session_file: Path, st: os.stat_result) -> Any:
    sidecar = session_listing_sidecar_path(session_file)
    try:
        raw = sidecar.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _LISTING_SIDECAR_UNAVAILABLE
    except OSError:
        _log.warning("session listing sidecar: unreadable %s", sidecar, exc_info=True)
        return _LISTING_SIDECAR_UNAVAILABLE
    try:
        payload = json.loads(raw)
    except ValueError:
        _log.warning("session listing sidecar: corrupt JSON in %s; rebuilding", sidecar)
        return _LISTING_SIDECAR_UNAVAILABLE
    if not isinstance(payload, dict) or payload.get("v") not in (1, _LISTING_SIDECAR_VERSION):
        return _LISTING_SIDECAR_UNAVAILABLE
    if payload.get("source_mtime") != st.st_mtime or payload.get("source_size") != st.st_size:
        return _LISTING_SIDECAR_UNAVAILABLE
    meta = payload.get("meta")
    if meta is None:
        return None
    if not isinstance(meta, dict):
        return _LISTING_SIDECAR_UNAVAILABLE
    if payload["v"] == 1 and meta.get("title") == "Untitled":
        return _LISTING_SIDECAR_UNAVAILABLE
    return {str(k): str(v) for k, v in meta.items()}


def _write_listing_sidecar(
    session_file: Path, st: os.stat_result, base: dict[str, str] | None
) -> None:
    sidecar = session_listing_sidecar_path(session_file)
    payload = {
        "v": _LISTING_SIDECAR_VERSION,
        "source_mtime": st.st_mtime,
        "source_size": st.st_size,
        "meta": base,
    }
    tmp = sidecar.parent / f"{sidecar.name}.{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(sidecar)
    except OSError:
        _log.warning("session listing sidecar: write failed for %s", sidecar, exc_info=True)
        tmp.unlink(missing_ok=True)


def refresh_session_listing_sidecar(session_file: Path, persisted_state: dict[str, Any]) -> None:
    try:
        st = session_file.stat()
    except OSError:
        _log.warning("session listing sidecar: cannot stat %s", session_file, exc_info=True)
        return
    base = _listing_base_from_state(persisted_state, session_file.stem)
    _write_listing_sidecar(session_file, st, base)
    with _meta_cache_lock:
        _meta_cache[str(session_file)] = (st.st_mtime, st.st_size, base)


def remove_session_listing_sidecar(session_file: Path) -> None:
    session_listing_sidecar_path(session_file).unlink(missing_ok=True)
    with _meta_cache_lock:
        _meta_cache.pop(str(session_file), None)
        _messages_cache.pop(str(session_file), None)


def _session_listing_base(p: Path) -> dict[str, str] | None:
    st = p.stat()
    key = str(p)
    with _meta_cache_lock:
        cached = _meta_cache.get(key)
        if cached is not None and cached[0] == st.st_mtime and cached[1] == st.st_size:
            return cached[2]

    base = _read_listing_sidecar(p, st)
    if base is _LISTING_SIDECAR_UNAVAILABLE:
        data = json.loads(p.read_text(encoding="utf-8"))
        base = _listing_base_from_state(data, p.stem) if isinstance(data, dict) else None
        _write_listing_sidecar(p, st, base)

    with _meta_cache_lock:
        _meta_cache[key] = (st.st_mtime, st.st_size, base)
    return base


def session_owner_identity(session_file: Path) -> dict[str, str] | None:
    """Just the fields `session_matches_request` reads, with no body parse.

    Returns `None` when the sidecar cannot answer (empty-history session, or a
    file written before sidecars existed); callers fall back to a full load.
    """
    base = _session_listing_base(session_file)
    if base is None:
        return None
    return {
        "user_id": base.get("raw_owner") or _default_legacy_user_id(),
        "working_dir": base.get("session_wd", ""),
    }


def _listing_identity(session_wd: str, memo: dict[str, dict[str, str]]) -> dict[str, str]:
    cached = memo.get(session_wd)
    if cached is not None:
        return cached
    workspace_path = resolved_workspace_path(session_wd) or ""
    repository_path = canonical_repository_path(session_wd) or ""
    identity = {
        "resolved_wd": workspace_path,
        "working_dir": workspace_path,
        "repository_id": repository_id_for_path(repository_path) if repository_path else "",
        "repository_name": repository_display_name(repository_path) if repository_path else "",
    }
    memo[session_wd] = identity
    return identity


def invalidate_session_list_cache() -> None:
    with _list_cache_lock:
        _list_cache.clear()


def migrate_persisted_session_identities(*, working_dir: str, default_user_id: str) -> int:
    """Backfill immutable identities before this process starts channels or serves requests."""
    from tars.server.session_store import session_save_lock

    migrated = 0
    for path in _sessions_dir(working_dir=working_dir).glob("*.json"):
        with session_save_lock(path.stem):
            try:
                original = path.read_bytes()
                state = json.loads(original)
            except FileNotFoundError:
                continue
            except ValueError:
                _log.warning("Skipping malformed session snapshot: %s", path)
                continue
            if not isinstance(state, dict):
                continue
            owner = state.get("user_id")
            missing_owner = not isinstance(owner, str) or not owner.strip()
            if missing_owner:
                state["user_id"] = default_user_id
            needs_identity_update = ensure_turn_uids(state) or missing_owner
            needs_update = needs_identity_update
            workspace_path = resolved_workspace_path(state.get("working_dir"))
            repository_path = canonical_repository_path(state.get("working_dir"))
            if workspace_path and repository_path:
                repository_id = repository_id_for_path(repository_path)
                if (state.get("working_dir"), state.get("repository_id")) != (workspace_path, repository_id):
                    state["working_dir"] = workspace_path
                    state["repository_id"] = repository_id
                    needs_update = True
            if not needs_update:
                continue
            temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                if path.read_bytes() != original:
                    if not needs_identity_update:
                        _log.warning("Session changed during repository metadata backfill: %s", path)
                        continue
                    raise RuntimeError(f"Session changed during identity migration: {path.stem}")
                temporary.replace(path)
            except OSError:
                if needs_identity_update:
                    raise
                _log.warning("Could not backfill session repository metadata: %s", path, exc_info=True)
                continue
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    _log.warning("Could not remove session migration temporary file: %s", temporary, exc_info=True)
            migrated += 1
    if migrated:
        invalidate_session_list_cache()
    return migrated


def _repository_group_key(meta: dict[str, str]) -> str:
    return meta.get("repository_id") or meta.get("working_dir") or ""


def _select_per_repository(
    items: list[dict[str, str]], *, per_repository_limit: int
) -> list[dict[str, str]]:
    """Return the newest sessions from each repository without a global cap."""
    selected_per_repository: dict[str, int] = {}
    selected_ids: set[str] = set()
    for meta in items:
        repository = _repository_group_key(meta)
        selected_count = selected_per_repository.get(repository, 0)
        if selected_count >= per_repository_limit:
            continue
        selected_per_repository[repository] = selected_count + 1
        selected_ids.add(meta["id"])
    return [meta for meta in items if meta["id"] in selected_ids]


def _limit_sessions(
    items: list[dict[str, str]],
    *,
    limit: int | None,
    per_repository_limit: int,
    project_scoped: bool,
) -> list[dict[str, str]]:
    if per_repository_limit <= 0:
        return items[:limit] if limit is not None else items
    per_workspace_limit = (
        min(limit, per_repository_limit)
        if limit is not None
        else per_repository_limit
    )
    if project_scoped:
        return items[:per_workspace_limit]
    return _select_per_repository(items, per_repository_limit=per_workspace_limit)


def list_sessions(
    *,
    working_dir: str,
    project_dir: str | None = None,
    user_id: str | None = None,
    limit: int | None = None,
    per_repository_limit: int = 7,
) -> list[dict[str, str]]:
    norm_project = canonical_repository_path(project_dir) if project_dir else None
    project_repository_id = repository_id_for_path(norm_project) if norm_project else None
    cache_key = (
        f"{working_dir}|{project_repository_id or ''}|{user_id or ''}|{identity_generation()}"
    )

    with _list_cache_lock:
        entry = _list_cache.get(cache_key)
        if entry is not None:
            ts, cached = entry
            if time.monotonic() - ts < _LIST_CACHE_TTL:
                return _limit_sessions(
                    cached,
                    limit=limit,
                    per_repository_limit=per_repository_limit,
                    project_scoped=project_repository_id is not None,
                )

    result = _list_sessions_uncached(
        working_dir=working_dir,
        project_repository_id=project_repository_id,
        user_id=user_id,
    )

    with _list_cache_lock:
        _list_cache[cache_key] = (time.monotonic(), result)

    return _limit_sessions(
        result,
        limit=limit,
        per_repository_limit=per_repository_limit,
        project_scoped=project_repository_id is not None,
    )


def _list_sessions_uncached(
    *, working_dir: str, project_repository_id: str | None, user_id: str | None
) -> list[dict[str, str]]:
    d = _sessions_dir(working_dir=working_dir)
    if not d.exists():
        return []
    items: list[dict[str, str]] = []
    identity_memo: dict[str, dict[str, str]] = {}
    for p in d.glob("*.json"):
        base = _session_listing_base(p)
        if base is None:
            continue
        identity = _listing_identity(base["session_wd"], identity_memo)
        if project_repository_id is not None:
            if project_repository_id != identity["repository_id"]:
                continue
        owner = base["raw_owner"] or _default_legacy_user_id()
        if user_id is not None and owner != user_id:
            continue
        items.append(
            {
                "id": base["id"],
                "title": base["title"],
                "updated_at": base["updated_at"],
                "owner": owner,
                **identity,
            }
        )
    # Sort by updated_at (descending) then title
    items.sort(key=lambda x: (x.get("updated_at") or ""), reverse=True)
    return items


def _session_messages(session_file: Path) -> list[str]:
    st = session_file.stat()
    key = str(session_file)
    with _meta_cache_lock:
        cached = _messages_cache.get(key)
    if cached is not None and cached[:2] == (st.st_mtime, st.st_size):
        return cached[2]
    history = json.loads(session_file.read_text(encoding="utf-8")).get("history") or []
    messages = [
        content
        for message in history
        if message.get("role") in ("user", "assistant")
        and isinstance(content := project_attachments(message).get("content"), str)
    ]
    with _meta_cache_lock:
        _messages_cache[key] = (st.st_mtime, st.st_size, messages)
    return messages


def _excerpt(text: str, match: re.Match[str]) -> str:
    start = max(0, match.start() - 30)
    return ("…" if start else "") + " ".join(text[start : start + 160].split())


def search_sessions(
    *, working_dir: str, user_id: str, query: str, limit: int = 50
) -> list[dict[str, str]]:
    """Chats with every word of the query in the title or in one message, title matches first."""
    words = [re.compile(re.escape(word), re.IGNORECASE) for word in query.split()]
    if not words:
        return []
    by_title: list[dict[str, str]] = []
    by_message: list[dict[str, str]] = []
    folder = _sessions_dir(working_dir=working_dir)
    for session in list_sessions(working_dir=working_dir, user_id=user_id, per_repository_limit=0):
        if all(word.search(session["title"]) for word in words):
            by_title.append({**session, "excerpt": ""})
        elif len(by_message) < limit:
            for text in _session_messages(folder / f"{session['id']}.json"):
                matches = [word.search(text) for word in words]
                if all(matches):
                    by_message.append({**session, "excerpt": _excerpt(text, matches[0])})
                    break
    return (by_title + by_message)[:limit]
