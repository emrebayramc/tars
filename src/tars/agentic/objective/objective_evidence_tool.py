"""Record model-cited, checkpointed objective evidence as acceptance records."""
from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Annotated

from pydantic import Field

from tars.agentic.evidence.invocation_evidence import redacted_invocation_output
from tars.agentic.objective.objective_acceptance import PREFIX, SEMANTIC_VERIFIER
from tars.agentic.objective.objective_acceptance_store import AcceptanceRecord
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import Record

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=160)]
_MAX_OBSERVATION_CHARS = 16000
_EXTERNAL_RECEIPT_PREFIX = "External invocation output omitted for credential safety;"
_GENERIC_SHELL_RECEIPT_PREFIX = "Shell output omitted for credential safety;"


def _external_observation(state, entry):
    """Use the server-recorded execution receipt, never an agent-authored substitute."""
    output = entry.get("output")
    if entry.get("name") != "Shell" or not isinstance(output, str) or not output.startswith((
        _EXTERNAL_RECEIPT_PREFIX,
        "ERROR: " + _EXTERNAL_RECEIPT_PREFIX,
    )):
        return None
    evidence = (state.get("_external_invocation_evidence_by_source_call") or {}).get(
        entry.get("call_id")
    )
    status = evidence.get("exit_status") if isinstance(evidence, dict) else None
    if (not isinstance(evidence, dict) or evidence.get("source_call_id") != entry.get("call_id")
            or evidence.get("tool") != "Shell" or evidence.get("started") is not True
            or not isinstance(status, dict) or status.get("state") != "exited"
            or type(status.get("code")) is not int or status["code"] != 0
            or evidence.get("reported_failure")
            or redacted_invocation_output(evidence) != output
            or entry.get("output_sha256") != sha256(output.encode("utf-8")).hexdigest()):
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "the checkpointed external execution receipt is "
            "unavailable or unsuccessful; use a new, successful observed check",
        )
    if evidence.get("stdout_truncated") or evidence.get("stderr_truncated"):
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "the credential-safe receipt is incomplete; run a "
            "bounded check whose final process status reflects its nested operations",
        )
    return {
        "exit_status": status,
        "stdout_excerpt": evidence.get("stdout_excerpt") or "",
        "stderr_excerpt": evidence.get("stderr_excerpt") or "",
        "stdout_truncated": evidence.get("stdout_truncated", False),
        "stderr_truncated": evidence.get("stderr_truncated", False),
    }


def _successful_shell_status(state, entry):
    if str(entry.get("output") or "").startswith((
        _GENERIC_SHELL_RECEIPT_PREFIX,
        "ERROR: " + _GENERIC_SHELL_RECEIPT_PREFIX,
    )):
        return False
    if state.get("_remote_execution_required"):
        execution = (state.get("_shell_execution_by_source_call") or {}).get(
            entry.get("call_id")
        )
        return (isinstance(execution, dict) and execution.get("state") == "exited"
                and type(execution.get("code")) is int and execution["code"] == 0
                and execution.get("output_truncated") is False)
    from tars.agentic.evidence.invocation_evidence import _shell_receipt_parts

    status, _, _ = _shell_receipt_parts(str(entry.get("output") or ""))
    return status.get("state") == "exited" and status.get("code") == 0


class EvidenceRequest(Record):
    revision: Annotated[int, Field(strict=True, ge=0)]
    node_id: Identifier
    criterion_id: Identifier
    evidence_call_id: Identifier


VERIFY_OBJECTIVE_EVIDENCE_DEFINITION = {
    "type": "function",
    "function": {
        "name": "VerifyObjectiveEvidence",
        "description": (
            "Cite one checkpointed Read or Shell result from this turn as evidence for one "
            "natural-language criterion. Cite only an observation that directly establishes "
            "it: a Read for properties visible in the file itself, an executed Shell check "
            "for measurements. A report asserting a measurement or CI result is not proof. "
            "Cite a Read made after the last edit. Leave a criterion open if proof is "
            "unavailable. Returns a server-issued acceptance record ID for complete_node, "
            "or an explicit provenance error."
        ),
        "parameters": EvidenceRequest.model_json_schema(),
    },
}


def checkpointed_evidence_is_current(state, call_id, name):
    from tars.agentic.workspace.read_evidence import current_read_call_ids, evidence_batch_key, invalidates_evidence

    if name == "Read":
        return call_id in current_read_call_ids(state)

    chain = state.get("_turn_function_chain") or []
    matches = [index for index, entry in enumerate(chain)
               if entry.get("call_id") == call_id and entry.get("name") == name]
    if not matches or (name == "Shell" and len(matches) != 1):
        return False
    source_index = matches[-1]
    source_batch = evidence_batch_key(chain[source_index])
    return not any(
        index != source_index
        and (index > source_index or evidence_batch_key(entry) == source_batch)
        and invalidates_evidence(entry)
        for index, entry in enumerate(chain)
    )


def _available_evidence_call_ids(state, revision):
    from tars.agentic.workspace.read_evidence import current_read_call_ids

    chain = state.get("_turn_function_chain") or []
    current_reads = current_read_call_ids(state)
    counts = Counter(entry.get("call_id") for entry in chain if entry.get("call_id"))
    origins = state.get("_objective_result_origins") or {}
    available = []
    for entry in chain:
        call_id, name = entry.get("call_id"), entry.get("name")
        origin = origins.get(call_id)
        output = entry.get("output")
        if (not call_id or counts[call_id] != 1 or name not in {"Read", "Shell"}
                or entry.get("turn_id") != state.get("_current_turn_id")
                or entry.get("execution_status") == "not_executed"
                or not isinstance(origin, dict)
                or origin.get("session_id") != (state.get("session_id") or state.get("id"))
                or origin.get("call_id") != call_id or origin.get("name") != name
                or origin.get("revision") != revision
                or origin.get("turn_id") != state.get("_current_turn_uid")
                or not isinstance(output, str) or not output
                or len(output) > _MAX_OBSERVATION_CHARS
                or output.startswith(("ERROR:", "BLOCKED:", "TIMEOUT:", "CACHED", "DUPLICATE"))
                or (output.startswith(_EXTERNAL_RECEIPT_PREFIX) and name != "Shell")
                or (entry.get("full_output_chars") and entry["full_output_chars"] != len(output)
                    and not (name == "Shell" and output.startswith(_EXTERNAL_RECEIPT_PREFIX)))
                or (name == "Read" and call_id not in current_reads)
                or (name == "Shell" and (
                    not _successful_shell_status(state, entry)
                    or not checkpointed_evidence_is_current(state, call_id, name)
                ))):
            continue
        if name == "Shell" and output.startswith(_EXTERNAL_RECEIPT_PREFIX):
            try:
                _external_observation(state, entry)
            except ObjectiveRuntimeError:
                continue
            available.append(call_id)
            continue
        if entry.get("full_output_chars"):
            artifact_path = entry.get("artifact_path")
            if not isinstance(artifact_path, str) or not artifact_path:
                continue
            if not Path(artifact_path).is_file():
                archived_hash = entry.get("archived_output_sha256")
                if (not state.get("_remote_execution_required") or not archived_hash
                        or archived_hash != sha256(output.encode("utf-8")).hexdigest()
                        or entry.get("output_sha256") != archived_hash):
                    continue
        available.append(call_id)
    return available[-8:]


def verify_objective_evidence(state, args):
    from tars.agentic.objective.objective_result_fence import require_origin
    from tars.agentic.objective.objective_tool import require_objective_mutation

    request = EvidenceRequest.model_validate(args)
    storage, tree = require_objective_mutation(state)
    if storage.acceptances is None or tree.revision != request.revision:
        raise ObjectiveRuntimeError("revision_conflict", "refresh the Objective Tree projection")
    node = tree.nodes.get(request.node_id)
    if node is None or node.id != tree.active_node_id or node.status != "active":
        raise ObjectiveRuntimeError("invalid_acceptance", "verification needs the active node")
    criterion = next((item for item in node.criteria if item.id == request.criterion_id), None)
    if criterion is None or criterion.description.startswith(PREFIX):
        raise ObjectiveRuntimeError(
            "unsupported_criteria", "use a matching Read for digest criteria",
        )
    if request.evidence_call_id.startswith("tool-tree:"):
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "objective change IDs are not evidence; verify an "
            "observed task artifact or check with a checkpointed Read or Shell call",
        )
    entries = [entry for entry in state.get("_turn_function_chain") or []
               if entry.get("call_id") == request.evidence_call_id]
    origin = (state.get("_objective_result_origins") or {}).get(request.evidence_call_id)
    if (len(entries) == 1 and entries[0].get("name") in {"Read", "Shell"}
            and isinstance(origin, dict) and origin.get("revision") != tree.revision):
        raise ObjectiveRuntimeError(
            "revision_conflict", "the observation predates the selected step's revision; "
            "run a fresh Read or Shell check after focusing the step. ManageEvidence "
            "replays context but cannot renew an observation's provenance",
        )
    if (len(entries) != 1 or not isinstance(origin, dict)
            or entries[0].get("name") not in {"Read", "Shell"}
            or entries[0].get("name") != origin.get("name")
            or origin.get("call_id") != request.evidence_call_id
            or entries[0].get("execution_status") == "not_executed"
            or origin.get("revision") != tree.revision):
        call_ids = ", ".join(_available_evidence_call_ids(state, tree.revision)) or "none"
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "checkpointed evidence unavailable; use an exact "
            f"Read or Shell evidence_call_id from this turn: {call_ids}. "
            "If none, run a fresh Read or Shell check after the last mutation",
        )
    require_origin(state, origin)
    entry = entries[0]
    if entry["name"] == "Read" and not checkpointed_evidence_is_current(
        state, request.evidence_call_id, "Read",
    ):
        raise ObjectiveRuntimeError(
            "revision_conflict", "artifact changed after the Read; read it after the final edit "
            "and verify before further mutations, or verify a current executed Shell check "
            "if it independently establishes the criterion",
        )
    if entry["name"] == "Shell" and not checkpointed_evidence_is_current(
        state, request.evidence_call_id, "Shell",
    ):
        raise ObjectiveRuntimeError(
            "revision_conflict", "another operation ran after the check; rerun the check "
            "after the final mutation and verify before another mutation",
        )
    output = entry.get("output")
    if (entry["name"] == "Shell" and state.get("_remote_execution_required")
            and not _successful_shell_status(state, entry)):
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "the IDE shell execution did not provide a complete, "
            "successful structured receipt; run a fresh check",
        )
    external_observation = _external_observation(state, entry)
    if (entry["name"] == "Shell" and not state.get("_remote_execution_required")
            and not _successful_shell_status(state, entry)):
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "the Shell check did not exit successfully; "
            "run a fresh successful check",
        )
    if isinstance(output, str) and len(output) > _MAX_OBSERVATION_CHARS:
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "observation is too long; make a bounded Read of the "
            "specific file property, or run a concise executed Shell check of the criterion "
            "and verify that check's evidence_call_id",
        )
    if (not isinstance(output, str) or not output
            or output.startswith(("ERROR:", "BLOCKED:", "TIMEOUT:", "CACHED", "DUPLICATE"))):
        raise ObjectiveRuntimeError("invalid_acceptance", "read a concise successful observation")
    if entry.get("full_output_chars") and external_observation is None:
        if entry["full_output_chars"] != len(output):
            raise ObjectiveRuntimeError("invalid_acceptance", "checkpointed evidence unavailable")
        artifact_path = entry.get("artifact_path")
        if not isinstance(artifact_path, str) or not artifact_path:
            raise ObjectiveRuntimeError("invalid_acceptance", "checkpointed evidence unavailable")
        try:
            with Path(artifact_path).open(encoding="utf-8", newline="") as artifact:
                archived_output = artifact.read(len(output) + 1)
        except (OSError, UnicodeError) as exc:
            archived_hash = entry.get("archived_output_sha256")
            if (not state.get("_remote_execution_required") or not archived_hash
                    or archived_hash != sha256(output.encode("utf-8")).hexdigest()
                    or entry.get("output_sha256") != archived_hash):
                raise ObjectiveRuntimeError(
                    "invalid_acceptance", "checkpointed evidence unavailable",
                ) from exc
            archived_output = output
        if output != archived_output:
            raise ObjectiveRuntimeError("invalid_acceptance", "checkpointed evidence unavailable")
    observation = {
        "tool": entry["name"], "arguments": json.loads(entry["arguments_json"]),
        "output": external_observation if external_observation is not None else output,
    }
    content = json.dumps(observation, ensure_ascii=False, sort_keys=True)
    record = AcceptanceRecord(
        session_id=tree.session_id, revision=tree.revision, root_id=tree.focused_root_id,
        node=node, evidence_origin=origin, artifact_sha256=sha256(content.encode()).hexdigest(),
        artifact_content=content, verifier=SEMANTIC_VERIFIER, criterion_id=criterion.id,
    )
    prior = storage.acceptances.load(tree.session_id, record.id)
    if prior is None:
        storage.acceptances.put(record)
    elif prior != record:
        raise ObjectiveRuntimeError("invalid_acceptance", "acceptance record changed")
    from tars.agentic.turn.turn_outcome import record_execution_event

    record_execution_event(
        state, "artifact_verified", evidence_id=record.id, node_id=node.id,
        criterion_id=criterion.id, call_id=request.evidence_call_id,
    )
    return json.dumps({"acceptance_record_id": record.id, "revision": tree.revision})
