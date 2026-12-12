"""Verify complete policy sources independently of ordinary workspace previews."""
from __future__ import annotations

import json

GUIDANCE_SNAPSHOT_KEY = "__workspace_guidance_snapshot__"
GUIDANCE_PATHS = frozenset({"AGENTS.md", ".tars/rules.md", ".tars/common_rules.md"})
LEGACY_POLICY_PREVIEW_BYTES = 64 * 1024
_UNAVAILABLE_REASONS = {
    "read_failed": "the executor could not read the policy",
    "invalid_utf8": "the policy is not valid UTF-8",
    "snapshot_budget": "the complete policy did not fit the workspace snapshot",
}


def reconcile_guidance_snapshot(payload, files, previous_unavailable):
    """Remove unverified prefixes and return explicit availability for the prompt."""
    unavailable = dict(previous_unavailable or {})

    def reject(path, reason):
        files.pop(path, None)
        unavailable[path] = f"{path}: {reason}; complete current policy text is unavailable."

    if GUIDANCE_SNAPSHOT_KEY not in payload:
        # Older IDEs clip at 64 KiB without metadata. A boundary-sized prefix
        # cannot be distinguished from a complete file; a complete Read can resolve it.
        for path in GUIDANCE_PATHS:
            source = payload.get(path)
            if not isinstance(source, str):
                continue
            if path not in files or files[path] != source:
                reject(path, "the policy was omitted or clipped by the workspace budget")
            elif len(source.encode("utf-8")) >= LEGACY_POLICY_PREVIEW_BYTES:
                reject(path, "legacy snapshot completeness is unknown at the preview boundary")
            else:
                unavailable.pop(path, None)
        return unavailable
    try:
        metadata = json.loads(payload[GUIDANCE_SNAPSHOT_KEY])
    except (TypeError, ValueError) as error:
        for path in GUIDANCE_PATHS:
            reject(path, f"invalid policy snapshot metadata ({type(error).__name__})")
        return unavailable
    if (not isinstance(metadata, dict) or type(metadata.get("version")) is not int
            or metadata["version"] != 1 or not isinstance(metadata.get("files"), dict)):
        for path in GUIDANCE_PATHS:
            reject(path, "unsupported policy snapshot metadata")
        return unavailable
    for path in GUIDANCE_PATHS:
        source = metadata["files"].get(path)
        if not isinstance(source, dict):
            reject(path, "no policy source receipt was supplied")
            continue
        status = source.get("state")
        if status == "missing" and path not in payload:
            files.pop(path, None)
            unavailable.pop(path, None)
        elif status == "present":
            text = files.get(path)
            byte_count = source.get("bytes")
            if (not isinstance(text, str) or type(byte_count) is not int or byte_count < 0
                    or len(text.encode("utf-8")) != byte_count or text != payload.get(path)):
                reject(path, "the snapshot does not contain the complete declared policy")
            else:
                unavailable.pop(path, None)
        elif status == "unavailable":
            reason = source.get("reason")
            reject(path, _UNAVAILABLE_REASONS.get(reason, "policy source unavailable")
                   if isinstance(reason, str) else "policy source unavailable")
        else:
            reject(path, "the policy receipt contradicts its content or has an invalid state")
    return unavailable
