from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from tars.server.chat_state import _now_utc

_log = logging.getLogger(__name__)

_LEGACY_WORKSPACE_PREFIXES = (
    "/mnt/tars-workspace",
)
# Git's scp-like remote syntax: `user@host:path`.
_SCP_LIKE_REMOTE = re.compile(r"[A-Za-z0-9._-]+@(?P<host>[A-Za-z0-9.-]+):[^:]+")


class WorkspaceError(RuntimeError):
    """Base error raised when a managed workspace cannot be used."""


class WorkspaceNotFoundError(WorkspaceError):
    """Raised when a workspace is absent or is owned by a different user."""


class WorkspaceValidationError(WorkspaceError):
    """Raised when a workspace clone request is unsafe or malformed."""


@dataclass
class ManagedWorkspace:
    id: str
    owner_id: str
    name: str
    repo_url: str
    path: str
    status: str
    created_at: str
    updated_at: str
    clone_job_id: str = ""
    branch: str = ""
    head: str = ""
    remote: str = ""
    error: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ManagedWorkspace | None:
        try:
            record = cls(
                id=str(raw["id"]),
                owner_id=str(raw["owner_id"]),
                name=str(raw["name"]),
                repo_url=str(raw["repo_url"]),
                path=str(raw["path"]),
                status=str(raw["status"]),
                created_at=str(raw["created_at"]),
                updated_at=str(raw["updated_at"]),
                clone_job_id=str(raw.get("clone_job_id") or ""),
                branch=str(raw.get("branch") or ""),
                head=str(raw.get("head") or ""),
                remote=str(raw.get("remote") or ""),
                error=str(raw.get("error") or ""),
            )
        except (KeyError, TypeError, ValueError):
            return None
        return record if record.id and record.owner_id and record.path else None

    def public_payload(self) -> dict[str, str]:
        return {
            "id": self.id,
            "name": self.name,
            "repo_url": self.repo_url,
            "status": self.status,
            "clone_job_id": self.clone_job_id,
            "branch": self.branch,
            "head": self.head,
            "remote": self.remote,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class ManagedWorkspaceStore:
    """Persist managed repository records and constrain execution to their root."""

    def __init__(self, *, working_dir: str, workspace_root: str | None = None):
        configured_registry_dir = (os.environ.get("TARS_WORKSPACE_REGISTRY_DIR") or "").strip()
        self._working_dir = Path(configured_registry_dir or working_dir).expanduser().resolve()
        configured_root = workspace_root or (os.environ.get("TARS_WORKSPACES_ROOT") or "").strip()
        self._root = (
            Path(configured_root).expanduser().resolve()
            if configured_root
            else self._working_dir / ".tars" / "workspaces"
        )
        self._registry_path = self._working_dir / ".tars" / "managed_workspaces.json"
        self._lock = threading.RLock()
        self._records = self._load(recover_interrupted_clones=True)

    @property
    def root(self) -> Path:
        return self._root

    def list_for_user(self, user_id: str) -> list[ManagedWorkspace]:
        with self._lock:
            self._refresh_locked()
            records = [record for record in self._records.values() if record.owner_id == user_id]
        return sorted(records, key=lambda record: record.updated_at, reverse=True)

    def restore_ephemeral_checkouts(self) -> None:
        with self._lock:
            self._refresh_locked()
            records = list(self._records.values())
        for record in records:
            if not record.repo_url:
                continue
            if record.status not in {"ready", "failed", "cloning"}:
                continue
            if (Path(record.path) / ".git").is_dir():
                continue
            _log.info(
                "restoring ephemeral checkout %s (%s) at %s",
                record.name,
                record.id,
                record.path,
            )
            self._clone_workspace(record.id, record.branch or None)

    def get_for_user(self, *, workspace_id: str, user_id: str) -> ManagedWorkspace:
        with self._lock:
            self._refresh_locked()
            record = self._records.get(workspace_id)
        if record is None or record.owner_id != user_id:
            # Treat foreign identifiers as absent so clients cannot enumerate
            # another user's workspaces.
            raise WorkspaceNotFoundError("Unknown workspace")
        return record

    def path_for_user(self, *, workspace_id: str, user_id: str, require_ready: bool = True) -> str:
        record = self.get_for_user(workspace_id=workspace_id, user_id=user_id)
        if require_ready and record.status != "ready":
            raise WorkspaceValidationError("Workspace is not ready")
        path = self._managed_path(Path(record.path))
        if not path.is_dir():
            raise WorkspaceValidationError("Workspace directory is unavailable")
        return str(path)

    def start_clone(
        self,
        *,
        user_id: str,
        repo_url: str,
        name: str | None = None,
        branch: str | None = None,
    ) -> ManagedWorkspace:
        clean_url = self._validate_repo_url(repo_url)
        clean_branch = self._validate_branch(branch)
        workspace_id = f"ws_{secrets.token_hex(12)}"
        destination = self._destination_for(user_id=user_id, workspace_id=workspace_id)
        now = _now_utc()
        record = ManagedWorkspace(
            id=workspace_id,
            owner_id=user_id,
            name=self._workspace_name(name, clean_url),
            repo_url=clean_url,
            path=str(destination),
            status="cloning",
            created_at=now,
            updated_at=now,
            clone_job_id=f"clone_{secrets.token_hex(12)}",
            branch=clean_branch or "",
        )
        with self._lock:
            self._refresh_locked()
            self._records[record.id] = record
            self._save_locked()
        threading.Thread(
            target=self._clone_workspace,
            args=(record.id, clean_branch),
            name=f"tars-workspace-{record.id[-8:]}",
            daemon=True,
        ).start()
        return record

    def ensure_existing(
        self,
        *,
        user_id: str,
        path: str,
        name: str | None = None,
        repo_url: str = "",
    ) -> ManagedWorkspace:
        """Return the managed record for an existing allowed repository, creating it once."""
        candidate = self._managed_path(Path(path))
        with self._lock:
            self._refresh_locked()
            for record in self._records.values():
                if record.owner_id == user_id and Path(record.path) == candidate:
                    return record
        return self.register_existing(
            user_id=user_id,
            path=str(candidate),
            name=name,
            repo_url=repo_url,
        )

    def register_existing(
        self,
        *,
        user_id: str,
        path: str,
        name: str | None = None,
        repo_url: str = "",
    ) -> ManagedWorkspace:
        """Register an already-provisioned repository under the managed root.

        This is intentionally service-only: deployers can bootstrap a repository without
        making arbitrary server paths reachable through the HTTP API.
        """
        candidate = self._managed_path(Path(path))
        if not candidate.is_dir():
            raise WorkspaceValidationError("Workspace directory is unavailable")
        workspace_id = f"ws_{secrets.token_hex(12)}"
        now = _now_utc()
        record = ManagedWorkspace(
            id=workspace_id,
            owner_id=user_id,
            name=self._workspace_name(name, repo_url or candidate.name),
            repo_url=repo_url.strip(),
            path=str(candidate),
            status="ready",
            created_at=now,
            updated_at=now,
        )
        self._update_git_metadata(record)
        with self._lock:
            self._refresh_locked()
            self._records[record.id] = record
            self._save_locked()
        return record

    def migrate_owner(self, *, source_user_id: str, target_user_id: str) -> None:
        """Adopt legacy surface-prefixed records into a shared owner namespace."""
        if not source_user_id or source_user_id == target_user_id:
            return
        with self._lock:
            self._refresh_locked()
            migrated = False
            target_paths = {
                Path(record.path): record.id
                for record in self._records.values()
                if record.owner_id == target_user_id
            }
            remove_ids: list[str] = []
            for record in list(self._records.values()):
                if record.owner_id != source_user_id:
                    continue
                path_key = Path(record.path)
                if path_key in target_paths:
                    remove_ids.append(record.id)
                    migrated = True
                    continue
                record.owner_id = target_user_id
                record.updated_at = _now_utc()
                target_paths[path_key] = record.id
                migrated = True
            for record_id in remove_ids:
                self._records.pop(record_id, None)
            if migrated:
                self._save_locked()

    def tree_for_user(
        self,
        *,
        workspace_id: str,
        user_id: str,
        relative_path: str = "",
        depth: int = 2,
        max_entries: int = 500,
    ) -> dict[str, Any]:
        root = Path(self.path_for_user(workspace_id=workspace_id, user_id=user_id))
        requested = self._tree_path(root, relative_path)
        if not requested.exists():
            raise WorkspaceNotFoundError("Workspace path was not found")
        if not requested.is_dir():
            raise WorkspaceValidationError("Workspace path is not a directory")
        bounded_depth = max(0, min(depth, 5))
        entries, truncated = self._tree_entries(
            root=root,
            directory=requested,
            depth=bounded_depth,
            remaining=max(1, min(max_entries, 1_000)),
        )
        return {
            "path": requested.relative_to(root).as_posix() if requested != root else "",
            "entries": entries,
            "truncated": truncated,
        }

    def _refresh_locked(self) -> None:
        self._records = self._load()

    def _load(self, *, recover_interrupted_clones: bool = False) -> dict[str, ManagedWorkspace]:
        if not self._registry_path.is_file():
            return {}
        try:
            raw = json.loads(self._registry_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise WorkspaceError(f"Failed to read workspace registry: {exc}") from exc
        except ValueError as exc:
            raise WorkspaceError(f"Failed to parse workspace registry: {exc}") from exc
        items = raw.get("workspaces") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            raise WorkspaceError("Workspace registry is malformed")
        records: dict[str, ManagedWorkspace] = {}
        migrated = False
        for item in items:
            record = ManagedWorkspace.from_dict(item) if isinstance(item, dict) else None
            if record is None:
                continue
            rewritten = self._rewrite_legacy_checkout_path(record.path)
            if rewritten != record.path:
                record.path = rewritten
                migrated = True
            try:
                self._managed_path(Path(record.path))
            except WorkspaceValidationError:
                continue
            if recover_interrupted_clones and record.status == "cloning":
                record.status = "failed"
                record.error = "Clone interrupted by a server restart. Retry the clone request."
                record.updated_at = _now_utc()
            records[record.id] = record
        if migrated:
            self._records = records
            self._save_locked()
        return records

    @staticmethod
    def _rewrite_legacy_checkout_path(path: str) -> str:
        raw = str(path or "")
        for prefix in _LEGACY_WORKSPACE_PREFIXES:
            if raw == prefix or raw.startswith(prefix + "/"):
                return "/workspace" + raw[len(prefix) :]
        return raw

    def _save_locked(self) -> None:
        self._registry_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"workspaces": [asdict(record) for record in self._records.values()]}
        temporary = self._registry_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self._registry_path)

    def _clone_workspace(self, workspace_id: str, branch: str | None) -> None:
        with self._lock:
            self._refresh_locked()
            record = self._records.get(workspace_id)
        if record is None:
            return
        destination = self._managed_path(Path(record.path))
        staging_root: Path | None = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            staging_root = Path(tempfile.mkdtemp(prefix=f"tars-ws-clone-{workspace_id[-8:]}-"))
            staging_repo = staging_root / "repo"
            command = ["git", "clone", "--depth", "1"]
            if branch:
                command.extend(["--branch", branch])
            command.extend(["--", record.repo_url, str(staging_repo)])
            protocols = "https:ssh:git"
            if urlparse(record.repo_url).scheme == "file":
                protocols += ":file"
            result = subprocess.run(
                command,
                cwd=str(staging_root),
                env={**os.environ, "GIT_ALLOW_PROTOCOL": protocols},
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "git clone failed").strip()
                raise WorkspaceValidationError(self._redact_remote(detail, record.repo_url))
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(
                staging_repo,
                destination,
                symlinks=True,
                ignore_dangling_symlinks=True,
            )
            self._update_git_metadata(record)
            record.status = "ready"
            record.error = ""
        except (OSError, subprocess.TimeoutExpired, WorkspaceValidationError) as exc:
            record.status = "failed"
            record.error = self._redact_remote(str(exc), record.repo_url)[:500]
            if destination.exists() and record.status == "failed":
                shutil.rmtree(destination, ignore_errors=True)
        finally:
            if staging_root is not None:
                shutil.rmtree(staging_root, ignore_errors=True)
            record.updated_at = _now_utc()
            with self._lock:
                self._refresh_locked()
                current = self._records.get(workspace_id)
                if current is None:
                    self._records[workspace_id] = record
                else:
                    current.status = record.status
                    current.error = record.error
                    current.branch = record.branch
                    current.head = record.head
                    current.remote = record.remote
                    current.updated_at = record.updated_at
                self._save_locked()

    def _update_git_metadata(self, record: ManagedWorkspace) -> None:
        root = self._managed_path(Path(record.path))
        try:
            record.branch = self._git_output(root, ["branch", "--show-current"]) or "detached"
            record.head = self._git_output(root, ["rev-parse", "--short", "HEAD"])
            record.remote = self._git_output(root, ["remote", "get-url", "origin"])
        except WorkspaceValidationError:
            record.branch = record.branch or ""
            record.head = ""
            record.remote = ""

    @staticmethod
    def _git_output(root: Path, arguments: list[str]) -> str:
        result = subprocess.run(
            ["git", *arguments],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            raise WorkspaceValidationError((result.stderr or result.stdout or "git failed").strip())
        return result.stdout.strip()

    def _destination_for(self, *, user_id: str, workspace_id: str) -> Path:
        owner_key = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:20]
        return self._managed_path(self._root / owner_key / workspace_id)

    def _managed_path(self, value: Path) -> Path:
        candidate = value.expanduser().resolve(strict=False)
        root = self._root.expanduser().resolve(strict=False)
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise WorkspaceValidationError("Workspace path escapes the managed root") from exc
        return candidate

    def _tree_path(self, root: Path, relative_path: str) -> Path:
        raw = (relative_path or "").strip().replace("\\", "/")
        candidate = self._managed_path(root / raw)
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise WorkspaceValidationError("Workspace tree path escapes the repository") from exc
        return candidate

    def _tree_entries(
        self, *, root: Path, directory: Path, depth: int, remaining: int
    ) -> tuple[list[dict[str, Any]], bool]:
        entries: list[dict[str, Any]] = []
        truncated = False
        try:
            children = sorted(
                directory.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower())
            )
        except OSError as exc:
            raise WorkspaceValidationError(str(exc)) from exc
        for child in children:
            if child.name == ".git":
                continue
            if len(entries) >= remaining:
                truncated = True
                break
            try:
                resolved = self._managed_path(child)
                resolved.relative_to(root)
            except (OSError, ValueError, WorkspaceValidationError):
                continue
            is_directory = resolved.is_dir()
            item: dict[str, Any] = {
                "name": child.name,
                "path": resolved.relative_to(root).as_posix(),
                "type": "directory" if is_directory else "file",
            }
            if is_directory and depth > 0:
                item["children"], child_truncated = self._tree_entries(
                    root=root,
                    directory=resolved,
                    depth=depth - 1,
                    remaining=remaining - len(entries),
                )
                truncated = truncated or child_truncated
            entries.append(item)
        return entries, truncated

    @staticmethod
    def _workspace_name(name: str | None, repo_url: str) -> str:
        supplied = (name or "").strip()
        if supplied:
            return supplied[:80]
        path = urlparse(repo_url).path.rstrip("/")
        inferred = path.rsplit("/", 1)[-1].removesuffix(".git")
        return inferred[:80] or "Workspace"

    @staticmethod
    def _validate_branch(branch: str | None) -> str | None:
        text = (branch or "").strip()
        if not text:
            return None
        if text.startswith("-") or any(char.isspace() or char == "\x00" for char in text):
            raise WorkspaceValidationError("Invalid branch")
        return text

    @staticmethod
    def _validate_repo_url(repo_url: str) -> str:
        text = (repo_url or "").strip()
        if (
            not text
            or text.startswith("-")
            or "\x00" in text
            or any(char.isspace() for char in text)
        ):
            raise WorkspaceValidationError("A valid repository URL is required")
        parsed = urlparse(text)
        if parsed.scheme == "file":
            allow_file_urls = (os.environ.get("TARS_WORKSPACES_ALLOW_FILE_URLS") or "").lower()
            if allow_file_urls not in {"1", "true", "yes"}:
                raise WorkspaceValidationError("file:// repositories are disabled")
            return text
        if parsed.scheme in {"https", "ssh", "git"}:
            host = parsed.hostname
        elif scp_like := _SCP_LIKE_REMOTE.fullmatch(text):
            host = scp_like["host"]
        else:
            raise WorkspaceValidationError("Repository URL must use HTTPS or SSH")
        configured_hosts = (os.environ.get("TARS_WORKSPACE_GIT_HOSTS") or "").strip()
        default_hosts = ("github.com", "gitlab.com", "bitbucket.org")
        host_values = configured_hosts.split(",") if configured_hosts else default_hosts
        allowed_hosts = {
            value.strip().lower()
            for value in host_values
            if value.strip()
        }
        if not host or host.lower() not in allowed_hosts:
            raise WorkspaceValidationError("Repository host is not allowed")
        return text

    @staticmethod
    def _redact_remote(text: str, repo_url: str) -> str:
        return text.replace(repo_url, "<repository>")
