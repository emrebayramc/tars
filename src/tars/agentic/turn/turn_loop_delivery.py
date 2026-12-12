"""Record remote Shell delivery receipts before session checkpointing."""

from __future__ import annotations

import json
from typing import Any

from tars.agentic.pull_requests.delivery_boundary import record_delivery_boundary


def record_delivery_boundary_from_batch(
    state: dict[str, Any],
    batch: list[tuple[str, str, dict[str, Any]]],
    results: list[dict[str, Any]],
    nonexecuted_ids: frozenset[str],
) -> None:
    entries = []
    evidence_by_call = state.get("_external_invocation_evidence_by_source_call") or {}
    for (call_id, name, args), result in zip(batch, results):
        if name != "Shell" or call_id in nonexecuted_ids:
            continue
        output = str(result.get("content") or "")
        evidence = evidence_by_call.get(call_id)
        if isinstance(evidence, dict):
            status = evidence.get("exit_status") or {}
            if (evidence.get("started") is not True
                    or status.get("state") != "exited" or status.get("code") != 0
                    or evidence.get("reported_failure")):
                continue
            stdout = str(evidence.get("stdout_excerpt") or "")
            stderr = str(evidence.get("stderr_excerpt") or "")
            output = "\x1eTARS_SHELL_RECEIPT\nExit code: 0\n\nstdout:\n" + stdout
            if stderr:
                output += "\n\nstderr:\n" + stderr
        entries.append({
            "name": name, "call_id": call_id,
            "arguments_json": json.dumps(args), "output": output,
        })
    record_delivery_boundary(state, entries=entries)
