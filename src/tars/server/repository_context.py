from __future__ import annotations

import copy
import hashlib
import json
import ntpath
import os
import posixpath
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlparse

from tars.server.repository_identities import (
    local_remote_url,
    record_identity,
    recorded_identity,
)

_WINDOWS_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|[\\/]{2}[^\\/])")
_REPOSITORY_IDENTITY_ENV = "TARS_REPOSITORY_IDENTITIES"
_GIT_ROOT_CACHE: dict[Path, tuple[float, Path | None]] = {}
_NEGATIVE_GIT_ROOT_CACHE_TTL_SECONDS = 1.0


def _local_git_repository_root(path: Path) -> Path | None:
    """Return a local checkout's Git root without changing non-Git paths."""
    cached = _GIT_ROOT_CACHE.get(path)
    if cached is not None:
        cached_at, cached_root = cached
        if (
            cached_root is not None
            or time.monotonic() - cached_at < _NEGATIVE_GIT_ROOT_CACHE_TTL_SECONDS
        ):
            return cached_root
        _GIT_ROOT_CACHE.pop(path, None)
    if not path.is_dir():
        return None
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(path),
            capture_output=True,
            text=True,
            timeout=1,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        _GIT_ROOT_CACHE[path] = (time.monotonic(), None)
        return None
    if result.returncode != 0:
        _GIT_ROOT_CACHE[path] = (time.monotonic(), None)
        return None
    root = result.stdout.strip()
    if not root:
        _GIT_ROOT_CACHE[path] = (time.monotonic(), None)
        return None
    resolved_root = Path(root).expanduser().resolve(strict=False)
    _GIT_ROOT_CACHE[path] = (time.monotonic(), resolved_root)
    return resolved_root


def _normalize_local_workspace_path(text: str) -> str | None:
    if "\x00" in text:
        return None
    normalized = os.path.realpath(os.path.expanduser(text))
    raw_roots = (os.environ.get("TARS_ALLOWED_WORKSPACE_ROOTS") or "").strip()
    if raw_roots:
        roots = [
            os.path.realpath(os.path.expanduser(entry.strip()))
            for entry in raw_roots.split(os.pathsep)
            if entry.strip()
        ]
    else:
        default_root = (
            os.path.splitdrive(os.getcwd())[0] + os.sep if os.name == "nt" else os.sep
        )
        roots = [default_root]
    for root in roots:
        if normalized == root:
            return root
        prefix = root if root.endswith(os.sep) else root + os.sep
        if normalized.startswith(prefix):
            return normalized
    return None


def resolved_workspace_path(value: str | None) -> str | None:
    """Return the selected execution directory without widening it to a Git root."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if _WINDOWS_ABSOLUTE_PATH.match(text):
        return str(PureWindowsPath(text)).replace("\\", "/")
    return _normalize_local_workspace_path(text)


def canonical_repository_path(value: str | None) -> str | None:
    """Return a stable repository-root identity for a workspace path.

    IDE-only Windows paths remain lexical because a backend on another platform
    cannot inspect them. Local Git checkout subdirectories collapse to their
    checkout root; ordinary directories retain their resolved filesystem path.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if _WINDOWS_ABSOLUTE_PATH.match(text):
        return str(PureWindowsPath(text)).replace("\\", "/")
    normalized = _normalize_local_workspace_path(text)
    if normalized is None:
        return None
    resolved = Path(normalized)
    git_root = _local_git_repository_root(resolved)
    return str(git_root or resolved)


def _configured_repository_identity(path: str) -> str | None:
    """Return the deployer-provided identity for a configured repository path.

    A backend cannot inspect an IDE-only path such as ``/home/user/project``.
    Deployments may therefore map each absolute repository path to a stable Git
    identity, allowing an IDE checkout and a relay checkout of that same
    repository to share sessions when both paths are listed with the same
    identity value.
    """
    raw = (os.environ.get(_REPOSITORY_IDENTITY_ENV) or "").strip()
    if not raw:
        return None
    try:
        identities = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("TARS_REPOSITORY_IDENTITIES must be valid JSON") from exc
    if not isinstance(identities, dict):
        raise RuntimeError("TARS_REPOSITORY_IDENTITIES must be a JSON object")
    canonical = canonical_repository_path(path)
    if canonical is None:
        return None
    for key, value in identities.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if canonical_repository_path(key) != canonical:
            continue
        identity = value.strip()
        if not identity or "://" in identity or any(char.isspace() for char in identity):
            continue
        return identity
    return None


def repository_identity_from_git_url(repo_url: str | None) -> str | None:
    """Return ``host/owner/repo`` for a GitHub-style clone URL, if parseable."""
    text = (repo_url or "").strip()
    if not text or any(char.isspace() for char in text):
        return None
    host = ""
    path = ""
    if text.startswith("git@") and ":" in text:
        host_path = text.split("@", 1)[1]
        host, path = host_path.split(":", 1)
    else:
        parsed = urlparse(text)
        host = parsed.hostname or ""
        path = parsed.path or ""
    path = path.strip("/").removesuffix(".git")
    if not host or not path or "/" not in path:
        return None
    return f"{host.lower()}/{path}"


def repository_identity_for_path(path: str) -> str | None:
    """Return the Git identity shared by every checkout of this repository."""
    configured = _configured_repository_identity(path)
    if configured is not None:
        return configured
    recorded = recorded_identity(path)
    if recorded is not None:
        return recorded
    local = repository_identity_from_git_url(local_remote_url(path))
    if local is not None:
        record_identity(path, local)
    return local


def record_repository_remote(workspace_path: str | None, remote_url: str | None) -> str | None:
    """Teach the backend which repository an IDE-only checkout path belongs to."""
    canonical = canonical_repository_path(workspace_path)
    identity = repository_identity_from_git_url(remote_url)
    if canonical is None or identity is None:
        return None
    record_identity(canonical, identity)
    return identity


def repository_display_name(path: str) -> str:
    identity = repository_identity_for_path(path)
    if identity is not None:
        return identity.rsplit("/", 1)[-1]
    return Path(path).name or path


def repository_id_for_path(path: str) -> str:
    """Return a stable repository identity, with a legacy path-hash fallback."""
    identity = repository_identity_for_path(path)
    if identity is not None:
        return f"repo:{identity}"
    digest = hashlib.sha256(path.encode("utf-8")).hexdigest()[:24]
    return f"repo_{digest}"


def apply_repository_context(state: dict[str, Any], working_dir: str | None) -> str | None:
    """Store the selected workspace and its stable repository identity separately."""
    workspace_path = resolved_workspace_path(working_dir)
    repository_path = canonical_repository_path(working_dir)
    if workspace_path is None or repository_path is None:
        return None
    state["working_dir"] = workspace_path
    state["repository_id"] = repository_id_for_path(repository_path)
    return workspace_path


def pin_turn_execution_context(state: dict[str, Any]) -> str:
    """Make the active state use its immutable selected-workspace snapshot."""
    path = resolved_workspace_path(state.get("_turn_working_dir"))
    if path is None:
        working_dir = state.get("working_dir")
        if not working_dir:
            return ""
        path = pin_turn_repository(state)
    repository_path = canonical_repository_path(path) or path
    repository_id = repository_id_for_path(repository_path)
    state["working_dir"] = path
    state["repository_id"] = repository_id
    state["_turn_working_dir"] = path
    state["_turn_repository_id"] = repository_id
    return path


def _local_executor_path(value: Any) -> str:
    """IDE paths are opaque here: never resolve them on the server filesystem."""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("invalid local path")
    module = ntpath if _WINDOWS_ABSOLUTE_PATH.match(value) else posixpath
    if not module.isabs(value) or module.normpath(value) != value:
        raise ValueError("local paths must be canonical absolute paths")
    return value


def register_executor_context(ctx: Any, state: dict[str, Any], *, owner_id: str,
                              session_id: str, visible_session_id: str, executor_id: str,
                              repository_id: str, local_root: str, local_cwd: str,
                              policy_revision: str, capability: str,
                              now: float | None = None) -> dict[str, Any]:
    from tars.execution_policy import binding_for_state, policy_for_state
    from tars.server.session_store import session_matches_request

    binding = binding_for_state(state)
    policy = policy_for_state(state)
    visible = ctx.sessions.get(visible_session_id)
    if (binding is None or policy_revision != policy.revision
            or capability != "tars-execution-v1" or not executor_id
            or ctx.sessions.get(session_id) is not state
            or not session_matches_request(state, user_id=owner_id)
            or not isinstance(visible, dict)
            or not session_matches_request(visible, user_id=owner_id)):
        raise ValueError("executor context ownership or capability mismatch")
    if visible_session_id != session_id:
        raise ValueError("executor context requires the visible session")
    actual_repo = str(state.get("_turn_repository_id") or state.get("repository_id") or "")
    visible_repo = str(visible.get("_turn_repository_id") or visible.get("repository_id") or "")
    if not repository_id or repository_id != actual_repo or visible_repo != repository_id:
        raise ValueError("executor context repository mismatch")
    root, cwd = _local_executor_path(local_root), _local_executor_path(local_cwd)
    module = ntpath if _WINDOWS_ABSOLUTE_PATH.match(root) else posixpath
    if module.commonpath([root, cwd]) != root:
        raise ValueError("local cwd outside root")
    timestamp = time.time() if now is None else now
    value = {"version": 1, "owner_id": owner_id, "session_id": session_id,
             "visible_session_id": visible_session_id, "executor_id": executor_id,
             "repository_id": repository_id, "local_root": root, "local_cwd": cwd,
             "policy_revision": policy_revision, "capability": capability}
    with binding.lock:
        existing = next((entry for entry in binding.contexts.values()
                         if all(entry.get(key) == val for key, val in value.items())), None)
        if existing is not None and existing["expires_at"] > timestamp:
            existing["expires_at"] = timestamp + 3600
            return copy.deepcopy(existing)
        value.update(context_id=uuid.uuid4().hex, context_epoch=uuid.uuid4().hex,
                     expires_at=timestamp + 3600)
        if binding.contexts:
            from tars.execution_approval import clear_approval

            binding.revoked_calls.update(binding.manifests)
            binding.revoked_calls.update(plan.identity["call_id"] for plan in binding.pending)
            binding.revoked_calls.update(binding.approved)
            clear_approval(state)
        binding.contexts.clear()
        binding.contexts[value["context_id"]] = value
        binding.context_live = lambda: (
            ctx.sessions.get(session_id) is state
            and ctx.sessions.get(visible_session_id) is visible
            and session_matches_request(state, user_id=owner_id)
            and session_matches_request(visible, user_id=owner_id)
            and session_id == visible_session_id
        )
        return copy.deepcopy(value)


def executor_context(state: dict[str, Any] | None, context_id: str | None = None,
                     *, now: float | None = None, executor_id: str | None = None) -> dict | None:
    from tars.execution_policy import binding_for_state

    binding = binding_for_state(state)
    if binding is None:
        return None
    timestamp = time.time() if now is None else now
    if (binding.live is not None and not binding.live()) or (
            binding.context_live is not None and not binding.context_live()):
        return None
    state = state or {}
    repository_id = str(state.get("_turn_repository_id") or state.get("repository_id") or "")
    for context in binding.contexts.values():
        if ((not context_id or context["context_id"] == context_id)
                and (not executor_id or context["executor_id"] == executor_id)
                and context["expires_at"] > timestamp
                and context["repository_id"] == repository_id
                and context["policy_revision"] == binding.policy.revision):
            return copy.deepcopy(context)
    return None


def remote_policy_context_block(state: dict[str, Any] | None) -> str | None:
    from tars.execution_policy import policy_for_state

    if not policy_for_state(state).configured or not state or not (
            state.get("_remote_execution_required") or state.get("_tool_result_queue") is not None):
        return None
    if executor_context(state) is not None:
        return None
    return "BLOCKED: an active owner-checked IDE executor context is required; no tool published."


def remote_execution_descriptor(state: dict[str, Any], call_id: str, *, context_id: str,
                                executor_id: str, expires_at: float,
                                now: float | None = None) -> dict[str, Any] | None:
    from tars.execution_policy import _digest, binding_for_state, compile_readonly, policy_block

    binding = binding_for_state(state)
    context = executor_context(state, context_id, executor_id=executor_id, now=now)
    frozen = binding.manifests.get(call_id) if binding else None
    if context is None or frozen is None:
        return None
    identity = frozen.identity
    if (identity["turn_id"] != state.get("_current_turn_id")
            or identity["source_turn_uid"] != state.get("_current_turn_uid")
            or not identity["source_turn_uid"]
            or policy_block(state, call_id, identity["tool"], identity["args"], identity["cwd"])):
        return None
    relative = os.path.relpath(identity["cwd"], identity["root"])
    local_module = ntpath if _WINDOWS_ABSOLUTE_PATH.match(context["local_root"]) else posixpath
    local_cwd = local_module.normpath(local_module.join(context["local_cwd"], relative))
    if local_module.commonpath([context["local_root"], local_cwd]) != context["local_root"]:
        return None
    execution = frozen.execution
    args = identity["args"]
    if frozen.readonly and identity["tool"] == "Shell":
        # Only relative operands can be remapped safely without executing on the server.
        if any(token.startswith("/") for token in shlex.split(args["command"])[1:]):
            return None
        if local_module is ntpath:
            return None
        def local_operand(value: str, cwd: str, root: str) -> str:
            result = posixpath.normpath(posixpath.join(cwd, value))
            if posixpath.commonpath([root, result]) != root:
                raise ValueError("local operand outside root")
            return result
        execution["argv"] = compile_readonly(
            args["command"], local_cwd, context["local_root"], path_mapper=local_operand,
        )
        if execution["argv"] is None:
            return None
        execution["executable"] = execution["argv"][0]
    descriptor = {"version": 1, "owner_id": context["owner_id"],
                  "session_id": context["session_id"],
                  "visible_session_id": context["visible_session_id"],
                  "call_id": call_id, "tool": identity["tool"], "args": args,
                  "source_turn_uid": identity["source_turn_uid"], "turn_id": identity["turn_id"],
                  "repository_id": identity["repository_id"],
                  "context_id": context["context_id"], "context_epoch": context["context_epoch"],
                  "executor_id": executor_id, "local_root": context["local_root"],
                  "local_cwd": local_cwd, "policy_revision": identity["policy_revision"],
                  "execution": execution}
    descriptor["manifest_digest"] = _digest(descriptor)
    descriptor["expires_at"] = min(expires_at, context["expires_at"])
    return descriptor


def pin_turn_repository(state: dict[str, Any]) -> str:
    """Snapshot the selected workspace and repository identity before tools run."""
    path = apply_repository_context(state, state.get("working_dir"))
    if path is None:
        raise RuntimeError("A TARS turn requires a repository context")
    repository_id = state["repository_id"]
    state["_turn_working_dir"] = path
    state["_turn_repository_id"] = repository_id
    return path
