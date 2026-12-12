"""Artifact paths and persistence for checkpointed tool output."""
from __future__ import annotations

import os
from hashlib import sha256
from pathlib import Path
from typing import Any

_SAFE_COMPONENT_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-"
)


def _artifact_component(value: str, fallback: str) -> str:
    safe = "".join(char if char in _SAFE_COMPONENT_CHARS else "_" for char in value)[:120]
    if safe and safe == value and safe not in {".", ".."}:
        return safe
    return f"{safe or fallback}~{sha256(value.encode()).hexdigest()}"


def _artifact_base_dir(state: dict[str, Any], cwd: str) -> Path:
    candidate = Path(cwd)
    if candidate.is_dir() and os.access(candidate, os.W_OK):
        return candidate / ".tars" / "tool-results"
    return Path(os.getcwd()) / ".tars" / "tool-results"


def tool_result_artifact_dir(state: dict[str, Any], cwd: str) -> str:
    sid = str(state.get("session_id") or state.get("id") or "unknown")
    return str(_artifact_base_dir(state, cwd) / _artifact_component(sid, "unknown"))


def tool_result_artifact_path(state: dict[str, Any], cwd: str, call_id: str) -> str:
    safe_call = _artifact_component(call_id, "call")
    return str(Path(tool_result_artifact_dir(state, cwd)) / f"{safe_call}.txt")


def _persist_tool_output_artifact(
    state: dict[str, Any], *, output: str, cwd: str, call_id: str
) -> str:
    artifact_path = tool_result_artifact_path(state, cwd, call_id)
    try:
        artifact = Path(artifact_path)
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(output, encoding="utf-8", newline="")
        return artifact_path
    except OSError as exc:
        errors: list[str] = state.setdefault("_tool_result_artifact_write_errors", [])
        errors.append(f"{call_id}: {exc}")
        return ""
