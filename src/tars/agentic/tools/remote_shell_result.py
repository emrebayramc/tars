"""Preserve IDE shell execution status separately from its human-readable output."""
from __future__ import annotations

from typing import Any

from tars.agentic.evidence.invocation_evidence import (
    record_external_invocation_evidence,
    redacted_invocation_output,
)
from tars.agentic.evidence.invocation_output import archive_invocation_output, credential_redacted_output


def shell_execution_status(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or type(raw.get("output_truncated")) is not bool:
        return {
            "state": "unknown", "code": None, "output_truncated": True,
            "metadata_error": "missing_or_malformed_shell_execution",
        }
    state, code = raw.get("state"), raw.get("code")
    if state == "exited" and type(code) is int:
        return {"state": state, "code": code, "output_truncated": raw["output_truncated"]}
    if isinstance(state, str) and state in {"timed_out", "not_executed", "unknown"} and code is None:
        result = {"state": state, "code": None, "output_truncated": raw["output_truncated"]}
        if raw.get("metadata_error") == "missing_or_malformed_shell_execution":
            result["metadata_error"] = raw["metadata_error"]
        return result
    return {
        "state": "unknown", "code": None, "output_truncated": True,
        "metadata_error": "missing_or_malformed_shell_execution",
    }


def prepare_remote_shell_result(
    state: dict[str, Any], call_id: str, arguments: dict[str, Any],
    result: dict[str, Any], cwd: str,
) -> str:
    status = shell_execution_status(result.get("shell_execution"))
    state.setdefault("_shell_execution_by_source_call", {})[call_id] = status
    content = str(result.get("content") or "")
    if status.get("metadata_error"):
        content = (
            "Executor protocol error: Shell completion metadata was not supplied "
            "in the required format. Exit status is unknown. Reading this saved "
            "output again cannot recover it; reconcile the original executor "
            "operation without repeating its side effects.\n\n" + content
        )
    invocation = record_external_invocation_evidence(
        state, source_call_id=call_id, fn_name="Shell", fn_args=arguments,
        output=content, cwd=cwd,
    )
    if invocation is not None:
        return redacted_invocation_output(invocation)
    archive_invocation_output(state, source_call_id=call_id, output=content, cwd=cwd)
    return credential_redacted_output(content)
