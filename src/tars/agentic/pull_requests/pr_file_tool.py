"""Read PR dependencies from an immutable repository revision, not a checkout."""
from __future__ import annotations

import base64
import json
import re
from hashlib import sha1
from pathlib import PurePosixPath
from urllib.parse import quote

from tars.agentic.pull_requests.pr_snapshot_tool import (
    _pull_request_coordinates,
    _run_gh,
    normalize_pull_request_reference,
)
from tars.agentic.tools.tool_timeout import TIMEOUT_CLASS_PROPERTY, TIMEOUT_SECONDS_PROPERTY
from tars.execution_github import github_operation

_COMMIT = re.compile(r"^[0-9a-f]{40}$")


def validate_file_request(revision, path, start_line=1, end_line=None):
    if not isinstance(revision, str) or not _COMMIT.fullmatch(revision):
        raise ValueError("revision must be a full lowercase commit SHA")
    if (not isinstance(path, str) or not path or "\x00" in path or "\\" in path
            or PurePosixPath(path).is_absolute() or ".." in path.split("/")):
        raise ValueError("path must be a repository-relative file path")
    if (type(start_line) is not int or start_line < 1
            or end_line is not None and (
                type(end_line) is not int or end_line < start_line
            )):
        raise ValueError("invalid file line range")
    if end_line is not None and end_line - start_line >= 200:
        raise ValueError("file reads must be bounded to at most 200 lines")


def get_pull_request_file(
    pr, revision, path, cwd, timeout_seconds, *, start_line=1, end_line=None,
):
    with github_operation(timeout_seconds):
        return _get_pull_request_file(
            pr, revision, path, cwd, timeout_seconds, start_line=start_line, end_line=end_line,
        )


def _get_pull_request_file(
    pr, revision, path, cwd, timeout_seconds, *, start_line=1, end_line=None,
):
    validate_file_request(revision, path, start_line, end_line)
    reference = normalize_pull_request_reference(pr)
    if reference.isdigit():
        metadata = _run_gh(
            ["gh", "pr", "view", reference, "--json", "url"], cwd, timeout_seconds,
        )
        if metadata.returncode:
            return f"ERROR: PR repository lookup failed: {metadata.stderr.strip()}"
        reference = json.loads(metadata.stdout)["url"]
    owner, repository, _ = _pull_request_coordinates(reference)
    endpoint = f"repos/{owner}/{repository}/contents/{quote(path, safe='/')}?ref={revision}"
    response = _run_gh(["gh", "api", endpoint], cwd, timeout_seconds)
    if response.returncode:
        detail = (response.stderr or response.stdout or "GitHub CLI failed.").strip()
        return f"ERROR: revision-pinned file retrieval failed: {detail}"
    payload = json.loads(response.stdout)
    if (not isinstance(payload, dict) or payload.get("type") != "file"
            or payload.get("path") != path or payload.get("encoding") != "base64"
            or not isinstance(payload.get("content"), str)):
        raise ValueError("GitHub did not return the requested revision-pinned file")
    body = base64.b64decode("".join(payload["content"].split()), validate=True)
    digest = sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
    if payload.get("sha") != digest:
        raise ValueError("revision-pinned file content does not match its Git blob SHA")
    content = body.decode("utf-8")
    lines = content.splitlines()
    end = min(end_line if end_line is not None else start_line + 199, len(lines))
    return json.dumps({
        "repository": f"{owner}/{repository}", "revision": revision, "path": path,
        "blob_sha": payload["sha"], "start_line": start_line, "end_line": end,
        "total_lines": len(lines),
        "content": "\n".join(
            f"{index + 1:6}|{line}" for index, line in enumerate(lines)
            if start_line <= index + 1 <= end
        ),
    }, ensure_ascii=False)


GET_PULL_REQUEST_FILE_DEFINITION = {
    "type": "function",
    "function": {
        "name": "GetPullRequestFile",
        "description": (
            "Read a changed file or dependency at the reviewed PR head SHA. "
            "Returns repository/revision provenance and a bounded line range."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "pr": {"type": "string", "description": "PR number or full GitHub PR URL."},
                "revision": {"type": "string", "pattern": "^[0-9a-f]{40}$"},
                "path": {"type": "string", "description": "Repository-relative file path."},
                "start_line": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
                "timeout_class": TIMEOUT_CLASS_PROPERTY,
                "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
            },
            "required": ["pr", "revision", "path"],
        },
    },
}
