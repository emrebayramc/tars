"""Keep PR identity and the file inventory usable without inline patch bodies."""

from __future__ import annotations

import json

_IDENTITY = (
    "url", "repository", "headRepository", "headRefName", "baseRefName",
    "headRefOid", "baseRefOid", "title", "state", "changedFileCount", "unchanged",
)
_FILE_FIELDS = ("filename", "previous_filename", "status", "sha", "additions", "deletions")


def _inventory(files):
    return [{key: file[key] for key in _FILE_FIELDS if key in file}
            for file in files if isinstance(file, dict)]


def project_pr_snapshot(result, limit, *, state, cwd, call_id):
    from tars.agentic.context.replay_evidence import _persist_tool_output_artifact

    try:
        snapshot = json.loads(result)
    except (TypeError, ValueError):
        return None
    if not isinstance(snapshot, dict):
        return None
    files = snapshot.get("files")
    if not isinstance(files, list) or snapshot.get("filesComplete") is not True:
        return None
    manifest = {
        **{key: snapshot[key] for key in _IDENTITY if key in snapshot},
        "files": _inventory(files), "filesComplete": True,
        "patchesIncluded": False,
    }
    delta = snapshot.get("reviewDelta")
    if isinstance(delta, dict):
        manifest["reviewDelta"] = {
            **{key: value for key, value in delta.items() if key != "files"},
            "files": _inventory(delta.get("files") or []),
            "patchesIncluded": False,
        }
    body = snapshot.get("body")
    if isinstance(body, str):
        manifest["body"] = body[:2000]
        manifest["bodyOmittedChars"] = max(0, len(body) - 2000)
    rendered = json.dumps(manifest, ensure_ascii=False, indent=2)
    if len(rendered) <= limit:
        return rendered
    # Large inventories get their own small-per-file archive, not a patch search.
    artifact = _persist_tool_output_artifact(
        state, output=rendered, cwd=cwd, call_id=call_id + "-inventory",
    )
    if not artifact:
        return None
    compact = {
        **{key: snapshot[key] for key in _IDENTITY if key in snapshot},
        "filesComplete": False, "filesOmitted": len(files), "patchesIncluded": False,
        "inventoryArtifact": artifact,
        "retrieval": "Read the complete metadata/file inventory here; patches remain in the snapshot archive.",
    }
    return json.dumps(compact, ensure_ascii=False, indent=2)
