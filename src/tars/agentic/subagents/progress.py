"""Task-local, evidence-linked working notes survive replay and explicit resumes."""
from __future__ import annotations

import json
from typing import Any

from tars.agentic.evidence.invocation_evidence import _parse_redacted_invocation_output
from tars.agentic.evidence.invocation_outcome import reported_failure
from tars.agentic.evidence.invocation_output import credential_redacted_output

PROGRESS_TOOL_NAME = "SubagentProgress"
PROGRESS_TOOL = {
    "type": "function", "name": PROGRESS_TOOL_NAME,
    "description": (
        "Optionally preserve established findings and the next implementation step. "
        "Call alone at a meaningful milestone, not as a prerequisite to execution. "
        "Cite retained task exchanges; "
        "implementation claims require execution receipts, not reads or evidence retrieval."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "findings": {"type": "string", "maxLength": 3000},
            "evidence_exchanges": {"type": "array", "maxItems": 8,
                                   "items": {"type": "integer", "minimum": 1}},
            "implementation_exchanges": {
                "type": "array", "maxItems": 8,
                "items": {"type": "integer", "minimum": 1},
                "description": "New execution receipts only; empty when no new implementation "
                               "has occurred. Cite earlier work in evidence_exchanges.",
            },
            "next_step": {
                "type": "string", "maxLength": 1500,
                "description": "Concrete next action. If ready to implement with no new "
                               "receipts, leave implementation_exchanges and discovery_reason empty.",
            },
            "discovery_reason": {
                "type": "string", "maxLength": 1500,
                "description": "Exact unresolved contract or contradictory evidence requiring "
                               "discovery instead of implementation; empty otherwise.",
            },
        },
        "required": ["findings", "evidence_exchanges", "implementation_exchanges",
                     "next_step", "discovery_reason"],
        "additionalProperties": False,
    },
}
PROGRESS_INSTRUCTIONS = (
    "\nUse retained findings and the parent's latest continuation to advance the assigned "
    "deliverable. SubagentProgress is an optional milestone note, never permission to "
    "execute. SubagentEvidence retrieves historical receipts; Read observes current files. "
    "Compaction alone is not a reason to repeat discovery. Reads and plans are not "
    "implementation or correctness evidence; report remaining validation honestly.\n"
)
_EXECUTION_TOOLS = frozenset({"Write", "MultiFileBulkStrReplace", "Delete", "Shell"})


def _executed_receipt(output: str) -> bool:
    # Preserve the native Shell marker: str.strip() removes its leading \x1e.
    if (not output.strip() or reported_failure(output)
            or output.lstrip().startswith(("NOT EXECUTED", "DUPLICATE"))):
        return False
    receipt = _parse_redacted_invocation_output(output)
    if receipt is None:
        return True
    status = receipt.get("exit_status")
    return (
        receipt.get("started") is True
        and isinstance(status, dict)
        and status.get("state") == "exited"
        and type(status.get("code")) is int
        and status["code"] == 0
        and not receipt.get("reported_failure")
    )


def record_progress(child: dict, transcript: list[dict], args: dict) -> str:
    properties = PROGRESS_TOOL["parameters"]["properties"]
    if set(args) != set(properties):
        return "ERROR: SubagentProgress requires all defined fields and no extra fields."
    for key in ("findings", "next_step", "discovery_reason"):
        value = args[key]
        if not isinstance(value, str) or len(value) > properties[key]["maxLength"]:
            return f"ERROR: Invalid {key}."
    if not args["findings"].strip() or not args["next_step"].strip():
        return "ERROR: Findings and next_step must be non-empty."
    count = (len(transcript) - 1) // 2
    for key in ("evidence_exchanges", "implementation_exchanges"):
        refs = args[key]
        if (not isinstance(refs, list) or len(refs) > 8
                or any(type(ref) is not int or not 1 <= ref <= count for ref in refs)):
            return (
                f"ERROR: {key} must reference retained task exchanges 1-{count}. "
                "Use ListSubagentEvidence for exact references; this note is optional."
            )
    if count and not args["evidence_exchanges"]:
        return "ERROR: Link established findings to retained evidence_exchanges."
    previous = child.get("_subagent_progress", {})
    for ref in args["implementation_exchanges"]:
        call, result = transcript[ref * 2 - 1:ref * 2 + 1]
        output = str(result.get("output", ""))
        if call.get("name") not in _EXECUTION_TOOLS or not _executed_receipt(output):
            return "ERROR: Implementation references require executed, non-failure receipts."
    # Keep historical implementation references without presenting them as new work.
    retained = set(child.get("_subagent_implementation_exchanges", []))
    retained.update(previous.get("implementation_exchanges", []))
    new_implementation = sorted(set(args["implementation_exchanges"]) - retained)
    retained.update(args["implementation_exchanges"])
    record = {
        **args, "recorded_exchange": count + 1,
        "new_implementation_exchanges": new_implementation,
        "qualification": "Model interpretation with linked receipts; not independent validation.",
    }
    # Notes are replayed and handed to the parent, so apply the same redaction as receipts.
    record = {key: credential_redacted_output(value) if isinstance(value, str) else value
              for key, value in record.items()}
    child["_subagent_implementation_exchanges"] = sorted(retained)
    child["_subagent_progress"] = record
    return json.dumps(record, ensure_ascii=False)


def progress_context(child: dict[str, Any], *, continuation=None) -> dict[str, Any]:
    retained = child.get("_subagent_implementation_exchanges") or (
        child.get("_subagent_progress") or {}
    ).get("implementation_exchanges", [])
    return {
        "established_work": child.get("_subagent_progress"),
        "implementation_evidence": {
            "count": len(retained), "latest_exchanges": retained[-8:],
            "qualification": "Cumulative model-linked receipts, not new work or validation.",
        },
        "parent_continuation": {
            key: credential_redacted_output(str(value))[:2000]
            for key, value in (
                continuation if continuation is not None
                else child.get("_subagent_continuation") or {}
            ).items()
            if key in {"checkpoint_iterations", "progress", "remaining_work"}
        },
    }


def prepare_progress_batch(batch: list, transcript: list[dict], child: dict) -> tuple[list, dict]:
    """Optional notes are local; real tools always use normal execution admission."""
    results = {}
    executable = []
    for call_id, name, args in batch:
        if name == PROGRESS_TOOL_NAME:
            output = (
                record_progress(child, transcript, args) if len(batch) == 1
                else "ERROR: Record optional SubagentProgress separately from execution tools."
            )
            results[call_id] = {"content": output}
        else:
            executable.append((call_id, name, args))
    return executable, results
