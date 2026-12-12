"""Primary-agent completion judgments backed by actual tool observations."""
from __future__ import annotations

from hashlib import sha256

from tars.agentic.evidence.tool_evidence_ref import EVIDENCE_REF_PREFIX, resolve_tool_evidence_refs
from tars.agentic.objective.objective_state import AttachEvidence, TransitionNode
from tars.agentic.objective.objective_work_view import ObjectiveContractError, completion_error
from tars.runtime_context import turn_scratch

NON_OUTCOME_EVIDENCE_TOOLS = frozenset({
    "UpdateObjectiveTree", "VerifyObjectiveEvidence", "TodoWrite",
    "GetObjectiveConstraint", "ListObjectiveWork", "ReadSkill",
})


def _evidence_error(call_id, issue, message, entry=None, **details):
    entry = entry or {}
    return ObjectiveContractError(
        "invalid_acceptance", message, issue=issue, source_call_id=call_id,
        tool=entry.get("name"), source_turn_id=entry.get("turn_id"),
        read_path=entry.get("read_path"),
        **details,
        lookup=None if issue in {
            "unconfirmed_execution", "failed_execution", "stale_read", "saved_evidence_index",
        } else {
            "tool": "ListInvocationEvidence",
            "arguments": {"source_call_id": call_id} if entry else {},
        },
    )


def _observation_index(state, wanted=None):
    entries = {}
    for chain in (state.get("_tool_evidence_by_turn") or {}).values():
        if not isinstance(chain, list):
            continue
        for entry in chain:
            if isinstance(entry, dict) and (cid := entry.get("call_id")) and not entry.get("inherited"):
                if wanted is None or cid == wanted:
                    entries.setdefault(cid, []).append(entry)
    # Replay is a context projection. Original receipts remain addressable after
    # that projection drops or abbreviates an older call.
    recorded = set(entries)
    for entry in state.get("_turn_function_chain") or []:
        cid = entry.get("call_id")
        if cid and (wanted is None or cid == wanted) and (cid not in recorded or not entry.get("inherited")):
            entries.setdefault(cid, []).append(entry)
    return entries


def _recorded_observation(state, call_id, index=None, criterion=None):
    entries = (_observation_index(state, call_id) if index is None else index).get(call_id)
    if not entries:
        external = (state.get("_external_invocation_evidence_by_source_call") or {}).get(call_id)
        if (isinstance(external, dict) and external.get("source_call_id") == call_id
                and external.get("tool") == "Shell" and external.get("started") is True):
            from tars.agentic.evidence.invocation_evidence import redacted_invocation_output

            entries = [{"call_id": call_id, "name": "Shell",
                        "output": redacted_invocation_output(external)}]
    if not entries:
        raise _evidence_error(call_id, "unknown_call", f"tool evidence unavailable: {call_id}", **(criterion or {}))
    entry = entries[-1]
    output = entry.get("output")
    if (entry.get("execution_status") in {"not_executed", "unknown"} or entry.get("objective_stale")
            or entry.get("is_error") is True or entry.get("failed") is True
            or not isinstance(output, str) or not output
            or output.startswith(("ERROR:", "BLOCKED:", "TIMEOUT:"))
            or entry.get("name") in NON_OUTCOME_EVIDENCE_TOOLS):
        raise _evidence_error(call_id, "ineligible_observation",
                              f"not an observed result: {call_id}", entry)
    if any(item.get("output") != output or item.get("name") != entry.get("name")
           or item.get("lookup_source_call_id") != entry.get("lookup_source_call_id")
           for item in entries):
        raise _evidence_error(call_id, "ambiguous_observation",
                              f"ambiguous tool evidence: {call_id}", entry)
    return entry


def _observation(state, call_id, *, index=None, current_reads=None, criterion=None):
    visited = set()
    while True:
        entry = _recorded_observation(state, call_id, index, criterion)
        if entry["name"] != "ListInvocationEvidence":
            break
        visited.add(call_id)
        source = entry.get("lookup_source_call_id")
        if not isinstance(source, str) or not source or source in visited:
            raise _evidence_error(
                call_id, "saved_evidence_index", "lookup has no verified original result", entry,
            )
        call_id = source
    output = entry["output"]
    if entry.get("name") == "Read":
        from tars.agentic.workspace.read_evidence import current_read_call_ids

        if call_id not in (current_read_call_ids(state) if current_reads is None else current_reads):
            raise _evidence_error(
                call_id, "stale_read",
                f"read is not current; re-read the file before completing work: {call_id}", entry,
                **(criterion or {}),
            )
    if entry.get("name") == "Shell":
        # A later operation does not undo an execution receipt. The primary model
        # judges whether that historical observation still proves the criterion.
        execution = (state.get("_shell_execution_by_source_call") or {}).get(call_id)
        external = (state.get("_external_invocation_evidence_by_source_call") or {}).get(call_id)
        if external is not None and external.get("reported_failure"):
            raise _evidence_error(call_id, "reported_execution_failure",
                                  f"execution reported failure: {call_id}", entry)
        if execution is None and external is not None:
            execution = external.get("exit_status") if external.get("started") is True else None
        if execution is None and not state.get("_remote_execution_required"):
            from tars.agentic.evidence.invocation_evidence import _shell_receipt_parts

            execution, _, _ = _shell_receipt_parts(output)
        if (not isinstance(execution, dict) or execution.get("state") != "exited"
                or type(execution.get("code")) is not int or execution["code"] != 0):
            from tars.agentic.evidence.receipt_provenance import execution_provenance

            known_failure = (
                isinstance(execution, dict) and execution.get("state") == "exited"
                and type(execution.get("code")) is int and execution["code"] != 0
            )
            raise _evidence_error(
                call_id, "failed_execution" if known_failure else "unconfirmed_execution",
                f"execution exited {execution['code']}: {call_id}" if known_failure else
                f"successful execution receipt unavailable: {call_id}",
                entry, **execution_provenance(state, call_id),
            )
    return entry


def _origin_issue(origin, entry, session_id, root_id):
    if (not isinstance(origin, dict) or not origin.get("root_id")
            or origin.get("call_id") != entry["call_id"] or origin.get("name") != entry["name"]):
        return "missing_evidence_origin"
    if origin.get("session_id") != session_id or origin["root_id"] != root_id:
        return "evidence_scope"
    return None


def lookup_ref_keys(state, call_ids):
    """Use the same chain of original receipts as terminal admission."""
    from tars.agentic.workspace.read_evidence import current_read_call_ids

    if not call_ids:
        return {}
    index = _observation_index(state)
    current_reads = current_read_call_ids(state)
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    root_id = (primary_scope_for_state(state) or {}).get("root_id")
    origins = state.get("_objective_result_origins") or {}
    keys = {}
    for call_id in call_ids:
        try:
            entry = _observation(state, call_id, index=index, current_reads=current_reads)
            if _origin_issue(origins.get(entry["call_id"]), entry, state.get("session_id") or state.get("id"), root_id):
                keys[call_id] = "ineligible_ref"
        except ObjectiveContractError as error:
            keys[call_id] = (
                "invalidated_evidence_ref" if error.details["issue"] == "stale_read" else
                "control_ref" if error.details["issue"] == "saved_evidence_index"
                or error.details.get("tool") in NON_OUTCOME_EVIDENCE_TOOLS else "ineligible_ref"
            )
    return keys


def rejected_completion_citations(state, selection, active_node_id):
    """Locate every unresolved or stale citation in the rejected terminal selection."""
    from tars.agentic.workspace.read_evidence import current_read_call_ids

    refs = {
        ref
        for completion in selection.completions
        for obs in completion.observations
        for ref in obs.source_call_ids
    }
    aliases = resolve_tool_evidence_refs(state, refs)
    index = _observation_index(state)
    reads = current_read_call_ids(state)
    invalid = {}
    for ref in refs:
        if ref.startswith(EVIDENCE_REF_PREFIX) and ref not in aliases:
            invalid[ref] = {"issue": "unknown_call", "source_call_id": ref}
            continue
        try:
            _observation(state, aliases.get(ref, ref), index=index, current_reads=reads)
        except ObjectiveContractError as error:
            # Other admission errors remain binding; this repair only handles missing/stale sources.
            if error.details["issue"] in {"unknown_call", "stale_read"}:
                invalid[ref] = {k: error.details[k] for k in ("issue", "source_call_id", "read_path")}
    return [
        {**invalid[ref], "node": completion.node_id or active_node_id, "criterion": obs.criterion_id}
        for completion in selection.completions for obs in completion.observations
        for ref in dict.fromkeys(obs.source_call_ids) if ref in invalid
    ]


def completion_evidence(
    action, tree, state, *, completing_node_ids=frozenset(), criteria=None,
):
    """Validate references; the primary model judges what the observations establish."""
    node = tree.nodes.get(action.node_id)
    if node is None or node.status in {"completed", "cancelled", "superseded"}:
        raise completion_error(
            tree, action.node_id, "unknown_node" if node is None else "terminal_node",
            "completion needs unfinished work; the recorded terminal state is unchanged",
        )
    for child in tree.nodes.values():
        if ((not child.required and child.id != tree.active_node_id)
                or child.status in {"completed", "superseded"}
                or child.id in completing_node_ids):
            continue
        ancestor = child.parent_id
        while ancestor is not None:
            if ancestor == node.id:
                raise completion_error(
                    tree, action.node_id, "unfinished_child",
                    f"active or required work remains unfinished: {child.id}",
                    status="unfinished_children", child_id=child.id, child_status=child.status,
                )
            ancestor = tree.nodes[ancestor].parent_id
    current_criteria = node.criteria if criteria is None else criteria
    evidence, observations, checks = completion_bindings(
        action, tree, state, criteria=current_criteria,
    )
    actions = [
        AttachEvidence(node_id=node.id, evidence_id=eid)
        for eid in observations if eid not in node.evidence_ids
    ]
    actions.append(TransitionNode(
        node_id=node.id, status="completed", reason=action.reason, completion_evidence=evidence,
    ))
    return actions, observations, checks


def completion_bindings(
    action, tree, state, *, criteria=None,
    recorded_terminal_evidence=None, recorded_observations=None,
):
    """Rebuild evidence authority from tool receipts, independently of plan translation."""
    if action.acceptance_record_ids:
        raise completion_error(
            tree, action.node_id, "legacy_acceptance_records",
            "Use evidence_by_criterion for primary work; acceptance_record_ids is not applicable.",
        )
    received = set(action.evidence_by_criterion)
    if criteria is None:
        criteria = tree.nodes[action.node_id].criteria
    by_id = {criterion.id: criterion for criterion in criteria}
    criterion_ids = set(by_id)
    if received != criterion_ids:
        raise completion_error(
            tree, action.node_id, "criterion_mismatch",
            "Map the current criteria to observed tool-call IDs.",
            expected_criterion_ids=sorted(criterion_ids),
            received_criterion_ids=sorted(received),
            missing_criterion_ids=sorted(criterion_ids - received),
            unexpected_criterion_ids=sorted(received - criterion_ids),
        )
    if not action.evidence_by_criterion:
        raise completion_error(
            tree, action.node_id, "missing_evidence", "Completion requires criterion evidence.",
        )
    invalid_counts = {key: len(ids) for key, ids in action.evidence_by_criterion.items()
                      if len(ids) > 16}
    if invalid_counts:
        raise completion_error(
            tree, action.node_id, "evidence_count",
            "Each criterion accepts at most 16 observed tool-call IDs.",
            invalid_evidence_counts=invalid_counts,
        )
    observations = {}
    evidence = {}
    observed_calls = {}
    short_refs = {
        ref for ids in action.evidence_by_criterion.values() for ref in ids
        if ref.startswith(EVIDENCE_REF_PREFIX)
    }
    aliases = resolve_tool_evidence_refs(state, short_refs)
    if missing := short_refs - aliases.keys():
        ref = min(missing)
        raise _evidence_error(ref, "unknown_call", f"unmatched evidence reference: {ref}",
                              active_at_rejection=tree.active_node_id)
    for criterion_id, call_ids in action.evidence_by_criterion.items():
        if not call_ids:
            if by_id[criterion_id].evidence_kind != "answer":
                raise completion_error(
                    tree, action.node_id, "answer_not_criterion",
                    "Only an answer-delivered criterion accepts terminal answer evidence.",
                )
            if recorded_terminal_evidence is not None:
                ids = recorded_terminal_evidence.get(criterion_id) or []
                if len(ids) != 1:
                    raise completion_error(
                        tree, action.node_id, "missing_terminal_answer",
                        "Recorded terminal answer evidence is unavailable.",
                    )
                evidence_id = ids[0]
                entry = (recorded_observations or {}).get(evidence_id)
                if (not isinstance(entry, dict) or entry.get("name") != "TerminalAnswer"
                        or entry.get("turn_id") != state.get("_current_turn_uid")
                        or not isinstance(entry.get("output_sha256"), str)
                        or len(entry["output_sha256"]) != 64
                        or any(ch not in "0123456789abcdef" for ch in entry["output_sha256"])
                        or not isinstance(entry.get("response_sha256"), str)
                        or len(entry["response_sha256"]) != 64
                        or evidence_id != (
                            f"primary-terminal-answer:{entry['turn_id']}:"
                            f"{entry['output_sha256']}"
                        )):
                    raise completion_error(
                        tree, action.node_id, "invalid_terminal_answer",
                        "Recorded terminal answer evidence changed.",
                    )
            else:
                source = turn_scratch(state).get("_terminal_answer_evidence")
                response = turn_scratch(state).get("_terminal_response_source")
                if (not isinstance(source, dict) or not isinstance(response, dict)
                        or source.get("turn_uid") != state.get("_current_turn_uid")
                        or response.get("turn_uid") != source["turn_uid"]
                        or response.get("content_sha256") != source.get("response_sha256")
                        or not source.get("answer")):
                    raise completion_error(
                        tree, action.node_id, "missing_terminal_answer",
                        "An empty call list requires the current completed terminal answer.",
                    )
                digest = sha256(source["answer"].encode()).hexdigest()
                evidence_id = f"primary-terminal-answer:{source['turn_uid']}:{digest}"
                entry = {
                    "name": "TerminalAnswer", "turn_id": source["turn_uid"],
                    "output_sha256": digest, "response_sha256": source["response_sha256"],
                }
            evidence[criterion_id] = [evidence_id]
            observations[evidence_id] = entry
            continue
        evidence[criterion_id] = []
        for call_id in dict.fromkeys(aliases.get(ref, ref) for ref in call_ids):
            if call_id not in observed_calls:
                observed_calls[call_id] = _observation(state, call_id, criterion={
                    "criterion_id": criterion_id, "criterion_node_id": action.node_id,
                    "active_at_rejection": tree.active_node_id,
                })
            entry = observed_calls[call_id]
            source_call_id = entry["call_id"]
            origin = (state.get("_objective_result_origins") or {}).get(source_call_id)
            issue = _origin_issue(origin, entry, tree.session_id, tree.focused_root_id)
            if issue == "missing_evidence_origin":
                raise completion_error(
                    tree, action.node_id, "missing_evidence_origin",
                    "the original observation has no matching objective provenance",
                    source_call_id=source_call_id,
                )
            if issue == "evidence_scope":
                raise completion_error(
                    tree, action.node_id, "evidence_scope", "evidence belongs to other work",
                    source_call_id=source_call_id, evidence_session_id=origin.get("session_id"),
                    evidence_root_id=origin.get("root_id"), expected_root_id=tree.focused_root_id,
                )
            digest = sha256(entry["output"].encode()).hexdigest()
            evidence_id = f"primary-observation:{source_call_id}:{digest}"
            if evidence_id in evidence[criterion_id]:
                continue
            evidence[criterion_id].append(evidence_id)
            observations[evidence_id] = {
                "call_id": source_call_id, "name": entry["name"], "output_sha256": digest,
                "turn_id": entry.get("turn_id", entry.get("inherited_from_turn_id")),
                "recorded_at": entry.get("recorded_at"),
            }
    checks = {(action.node_id, criterion, eid) for criterion, ids in evidence.items() for eid in ids}
    return evidence, observations, checks
