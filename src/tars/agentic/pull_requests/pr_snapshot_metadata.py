"""GitHub PR identity shared by snapshots and checkout verification."""

from __future__ import annotations

import re
from typing import Any


def pull_request_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    head, base = payload["head"], payload["base"]
    repository = base["repo"]["full_name"]
    head_repository = head.get("repo")
    metadata = {
        "url": payload["html_url"],
        "repository": repository,
        "headRepository": (
            {"nameWithOwner": head_repository["full_name"], "url": head_repository["html_url"]}
            if isinstance(head_repository, dict) else None
        ),
        "headRefName": head["ref"],
        "baseRefName": base["ref"],
        "headRefOid": head["sha"],
        "baseRefOid": base["sha"],
        "title": payload["title"],
        "body": payload.get("body") or "",
        "state": "MERGED" if payload.get("merged") else str(payload["state"]).upper(),
        "changedFileCount": payload["changed_files"],
    }
    if any(not isinstance(metadata[field], str) or not metadata[field]
           for field in ("url", "repository", "headRefName", "baseRefName", "title")):
        raise ValueError("PR lookup returned incomplete identity")
    if any(not isinstance(metadata[field], str)
           or not re.fullmatch(r"[0-9a-f]{40}", metadata[field])
           for field in ("headRefOid", "baseRefOid")):
        raise ValueError("PR lookup returned invalid commit SHAs")
    if (not isinstance(metadata["body"], str)
            or type(metadata["changedFileCount"]) is not int
            or metadata["changedFileCount"] < 0):
        raise ValueError("PR lookup returned invalid metadata")
    return metadata
