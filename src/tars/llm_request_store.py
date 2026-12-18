"""Immutable HTTP request bodies, stored outside model/session context."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import zlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

_REQUEST_ID = re.compile(r"[0-9]{20}-[0-9a-f]{32}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_log = logging.getLogger("tars.llm_request_store")


class CaptureReadError(Exception):
    def __init__(self, request_id: str, error: Exception) -> None:
        super().__init__(f"Stored request {request_id} is unreadable")
        self.failure = {
            "id": request_id,
            "purpose": "capture_read",
            "capture_error": {"type": type(error).__name__, "message": str(error)},
        }


def request_store_path(session_file: Path) -> Path:
    parent = os.path.realpath(str(session_file.parent))
    candidate = os.path.realpath(os.path.join(parent, f"{session_file.stem}.llm-requests"))
    if not candidate.startswith(parent + os.sep):
        raise ValueError("Invalid session request store path")
    return Path(candidate)


def initialize_request_store(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def save_request(path: Path, metadata: dict[str, Any], body: bytes) -> None:
    request_id = metadata["id"]
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise ValueError("Invalid request capture id")
    # Publish body and metadata together. Never recreate a deleted session's folder.
    file = NamedTemporaryFile(dir=path, suffix=".tmp", delete=False)
    temporary = Path(file.name)
    try:
        with file:
            with ZipFile(file, "w", compression=ZIP_DEFLATED) as archive:
                archive.writestr("metadata.json", json.dumps(metadata))
                archive.writestr("body.json", body)
        temporary.replace(path / f"{request_id}.zip")
    finally:
        temporary.unlink(missing_ok=True)


def _read_archive(file: Path, *, include_body: bool = False) -> tuple[dict[str, Any], bytes | None]:
    try:
        with ZipFile(file) as archive:
            metadata = json.loads(archive.read("metadata.json"))
            string_fields = ("id", "session_id", "model", "purpose", "captured_at", "method", "endpoint", "sha256")
            if not isinstance(metadata, dict) or any(
                not isinstance(metadata.get(key), str) for key in string_fields
            ):
                raise ValueError("Invalid captured request metadata")
            if metadata["id"] != file.stem or not _REQUEST_ID.fullmatch(metadata["id"]):
                raise ValueError("Captured request identity does not match its archive")
            if (not _SHA256.fullmatch(metadata["sha256"])
                    or type(metadata.get("body_bytes")) is not int or metadata["body_bytes"] < 0
                    or "turn_uid" not in metadata
                    or (metadata["turn_uid"] is not None and not isinstance(metadata["turn_uid"], str))):
                raise ValueError("Invalid captured request integrity or turn metadata")
            body = archive.read("body.json") if include_body else None
        if body is not None and (
            len(body) != metadata["body_bytes"]
            or hashlib.sha256(body).hexdigest() != metadata["sha256"]
        ):
            raise ValueError("Captured request body failed its integrity check")
        return metadata, body
    except (OSError, BadZipFile, KeyError, ValueError, RuntimeError, zlib.error) as error:
        _log.error("Cannot read captured request %s", file.stem, exc_info=True)
        raise CaptureReadError(file.stem, error) from error


def list_requests(
    path: Path, *, turn_uid: str | None = None, before: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    if not path.exists():
        return {"records": [], "read_failures": [], "next_before": None}
    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    cursor: str | None = None
    has_more = False
    for file in sorted(path.rglob("*.zip"), key=lambda item: item.name, reverse=True):
        if before is not None and file.stem >= before:
            continue
        failure = None
        try:
            metadata, _ = _read_archive(file)
        except CaptureReadError as error:
            failure = error.failure
        else:
            if turn_uid is not None and metadata["turn_uid"] != turn_uid:
                continue
        if len(records) + len(failures) >= limit:
            has_more = True
            break
        cursor = file.stem
        if failure is not None:
            failures.append(failure)
        else:
            records.append(metadata)
    return {
        "records": records,
        "read_failures": failures,
        "next_before": cursor if has_more else None,
    }


def load_request(path: Path, request_id: str) -> tuple[dict[str, Any], bytes] | None:
    if not _REQUEST_ID.fullmatch(request_id):
        return None
    root = os.path.realpath(str(path))
    file = next((item for item in path.rglob("*.zip") if item.stem == request_id), None)
    if file is None:
        return None
    resolved_file = os.path.realpath(str(file))
    if not resolved_file.startswith(root + os.sep):
        return None
    metadata, body = _read_archive(Path(resolved_file), include_body=True)
    assert body is not None
    return metadata, body
