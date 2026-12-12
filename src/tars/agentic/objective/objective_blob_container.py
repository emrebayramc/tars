"""Conditional-write blob containers for objective records: a local directory or Azure Blob.

Stores read a record with its version token and write only when that token still
matches (or, with no token, only when the record is absent). Lost write
acknowledgements surface as ``BlobAckUnknownError`` so callers reconcile from a fresh read.
"""
from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlparse


class BlobStoreError(RuntimeError):
    """Base class for container failures."""


class BlobMissingError(BlobStoreError):
    """The named record does not exist."""


class BlobConflictError(BlobStoreError):
    """The write precondition failed: the record changed or already exists."""


class BlobAckUnknownError(BlobStoreError):
    """The write may or may not have been applied."""


class BlobUnavailableError(BlobStoreError):
    """The container could not serve or rejected the request."""


class LocalBlobContainer:
    """Records as files under one directory; writes are atomic renames under a process lock."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _path(self, name: str) -> Path:
        path = (self.root / name).resolve()
        if self.root.resolve() not in path.parents:
            raise ValueError("blob name escapes the container")
        return path

    @staticmethod
    def _token(path: Path) -> str:
        stat = path.stat()
        return f"{stat.st_ino}-{stat.st_mtime_ns}-{stat.st_size}"

    def read(self, name: str, *, max_bytes: int) -> tuple[bytes, str]:
        path = self._path(name)
        with self._lock:
            try:
                token = self._token(path)
                if path.stat().st_size > max_bytes:
                    raise BlobUnavailableError(f"{name} exceeds size limit")
                return path.read_bytes(), token
            except FileNotFoundError as exc:
                raise BlobMissingError(name) from exc

    def write(self, name: str, payload: bytes, *, token: str | None) -> str:
        path = self._path(name)
        with self._lock:
            current = self._token(path) if path.exists() else None
            if current != token:
                raise BlobConflictError(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, path)
            except BaseException:
                Path(temp).unlink(missing_ok=True)
                raise
            return self._token(path)

    def names(self, prefix: str) -> list[str]:
        directory = self._path(prefix.rstrip("/"))
        if not directory.is_dir():
            return []
        return sorted(
            f"{prefix.rstrip('/')}/{path.name}" for path in directory.iterdir()
            if path.is_file() and not path.name.startswith(".tmp-")
        )


class AzureBlobContainer:
    """Adapter for an authenticated, primary-endpoint ``ContainerClient``.

    Automatic retries are disabled: an ambiguous write outcome must be reconciled
    by the caller, never repeated by the SDK.
    """

    def __init__(self, client):
        host = urlparse(client.url).hostname or ""
        if "-secondary." in host or client.location_mode != "primary":
            raise ValueError("objective storage requires the primary endpoint")
        self.client = client

    def read(self, name: str, *, max_bytes: int) -> tuple[bytes, str]:
        from azure.core.exceptions import AzureError, ResourceNotFoundError

        try:
            download = self.client.get_blob_client(name).download_blob(
                retry_total=0, retry_to_secondary=False,
            )
            if download.size > max_bytes:
                raise BlobUnavailableError(f"{name} exceeds size limit")
            payload = download.readall()
        except ResourceNotFoundError as exc:
            # A missing container is a configuration failure, not an empty record.
            if getattr(exc, "error_code", None) == "BlobNotFound":
                raise BlobMissingError(name) from exc
            raise BlobUnavailableError("objective container is unavailable") from exc
        except AzureError as exc:
            raise BlobUnavailableError(f"{name} could not be read") from exc
        token = download.properties.etag
        if not token:
            raise BlobUnavailableError(f"{name} has no ETag")
        return payload, token

    def write(self, name: str, payload: bytes, *, token: str | None) -> str:
        from azure.core import MatchConditions
        from azure.core.exceptions import (
            AzureError,
            HttpResponseError,
            ResourceExistsError,
            ResourceModifiedError,
            ServiceRequestError,
            ServiceResponseError,
        )

        conditions = (
            {"etag": token, "match_condition": MatchConditions.IfNotModified}
            if token is not None else
            {"match_condition": MatchConditions.IfMissing}
        )
        try:
            response = self.client.get_blob_client(name).upload_blob(
                payload, blob_type="BlockBlob", overwrite=True,
                retry_total=0, retry_to_secondary=False, **conditions,
            )
        except (ResourceModifiedError, ResourceExistsError) as exc:
            raise BlobConflictError(name) from exc
        except (ServiceRequestError, ServiceResponseError) as exc:
            raise BlobAckUnknownError(name) from exc
        except HttpResponseError as exc:
            if exc.status_code == 412:
                raise BlobConflictError(name) from exc
            if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 408:
                raise BlobAckUnknownError(name) from exc
            raise BlobUnavailableError("storage rejected write") from exc
        except AzureError as exc:
            raise BlobAckUnknownError(name) from exc
        return str((response or {}).get("etag") or "")

    def names(self, prefix: str) -> list[str]:
        from azure.core.exceptions import AzureError

        try:
            return [item.name for item in self.client.list_blobs(name_starts_with=prefix)]
        except AzureError as exc:
            raise BlobUnavailableError(f"could not list {prefix}") from exc
