"""Retain every successful bounded file read, not only the most recent range."""
from __future__ import annotations


def pinned_reads(entry):
    reads = entry.get("pinned_reads")
    if isinstance(reads, list):
        return [read for read in reads if isinstance(read, dict) and read.get("artifact_path")]
    artifact = entry.get("artifact_path")
    return [{"artifact_path": artifact}] if isinstance(artifact, str) and artifact else []


def record_pinned_read(entry, payload, tool_entry):
    reads = pinned_reads(entry)
    call_id = str(tool_entry.get("call_id") or "")
    artifact = tool_entry.get("artifact_path")
    if isinstance(artifact, str) and artifact and not any(
        read.get("call_id") == call_id for read in reads
    ):
        reads.append({
            "call_id": call_id, "artifact_path": artifact,
            "start_line": payload.get("start_line"), "end_line": payload.get("end_line"),
            "blob_sha": payload.get("blob_sha"),
        })
    entry.update(
        status="read", read_call_id=call_id, revision=payload["revision"],
        repository=payload.get("repository"), artifact_path=artifact, pinned_reads=reads,
    )
