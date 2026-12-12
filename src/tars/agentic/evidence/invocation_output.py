from __future__ import annotations

from hashlib import sha256
from typing import Any

from tars.credential_redaction import redact_credentials as credential_redacted_output
from tars.runtime_context import turn_scratch


def archive_invocation_output(
    state: dict[str, Any], *, source_call_id: str, output: str, cwd: str | None
) -> None:
    """Retain safe full evidence independently of the inline lifecycle receipt."""
    from tars.agentic.context.replay_evidence import _persist_tool_output_artifact

    cwd = cwd or state.get("working_dir")
    if not cwd or not source_call_id:
        return
    safe_output = credential_redacted_output(output)
    artifact = _persist_tool_output_artifact(
        state, output=safe_output, cwd=cwd, call_id=source_call_id
    )
    if artifact:
        # The checkpoint consumes this marker instead of overwriting the archive
        # with the bounded receipt; explicit requests hydrate the complete body.
        turn_scratch(state).setdefault("_full_output_artifact_chars", {})[source_call_id] = max(
            1, len(safe_output)
        )
        turn_scratch(state).setdefault("_full_output_artifact_sha256", {})[source_call_id] = sha256(
            safe_output.encode("utf-8")
        ).hexdigest()
