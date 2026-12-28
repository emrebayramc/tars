"""Server-owned Objective Tree origins and read-only result acceptance."""
from __future__ import annotations

import json
from copy import deepcopy
from hashlib import sha256
from time import time

from tars.agentic.model.model_result_fence import call_model_with_origin
from tars.agentic.objective.objective_compatibility import publish_compatibility_view
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_step_admission import (
    execute_step_blocked_batch,
    objective_step_admission,
)
from tars.agentic.objective.objective_step_admission import (
    objective_step_block as objective_step_block,
)
from tars.agentic.objective.objective_storage import storage_for_state
from tars.agentic.objective.objective_tool import _trusted_turn


def argument_digest(args):
    return sha256(json.dumps(args, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False).encode()).hexdigest()


def safe_origin(origin):
    if not isinstance(origin, dict):
        return deepcopy(origin)
    record = deepcopy(origin)
    if "arguments" in record and not isinstance(record["arguments"], dict):
        from tars.agentic.evidence.invocation_output import credential_redacted_output

        record["arguments"] = {
            "invalid_arguments_json": "[invalid Shell arguments redacted]"
            if record.get("name") == "Shell" else credential_redacted_output(
                json.dumps(record["arguments"], ensure_ascii=False)),
        }
        return record
    if record.get("name") == "Shell":
        from tars.agentic.evidence.invocation_output import credential_redacted_output

        args = record.get("arguments") or {}
        record["arguments"] = {
            key: "[redacted Shell command; exact arguments bound by digest]" if key == "command"
            else credential_redacted_output(value) if isinstance(value, str) else value
            for key, value in args.items()
        }
    return record


def _safe_observation_content(value):
    from tars.agentic.evidence.invocation_output import credential_redacted_output

    if callable(getattr(value, "model_dump", None)):
        value = value.model_dump(mode="json")
    if isinstance(value, str):
        return credential_redacted_output(value)
    if isinstance(value, (list, tuple)):
        return type(value)(_safe_observation_content(item) for item in value)
    if not isinstance(value, dict):
        return (
            deepcopy(value) if value is None or isinstance(value, (bool, int, float))
            else credential_redacted_output(str(value))
        )
    safe = deepcopy(value)
    if safe.get("name") == "Shell" and "arguments" in safe:
        args = safe["arguments"]
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = None
        if isinstance(args, dict):
            redacted = safe_origin({"name": "Shell", "arguments": args})["arguments"]
            safe["arguments"] = (
                json.dumps(redacted, ensure_ascii=False)
                if isinstance(safe["arguments"], str) else redacted
            )
        else:
            safe["arguments"] = "[redacted malformed Shell arguments]"
    for key, item in safe.items():
        # Response identities and bindings are metadata, not observation text.
        if key not in {"id", "call_id", "tool_call_id", "name", "type", "status",
                       "arguments_digest"}:
            safe[key] = _safe_observation_content(item)
    return safe


def safe_observations(observations):
    safe = deepcopy(observations)
    for observation in safe:
        observation["origin"] = safe_origin(observation.get("origin"))
        result = observation.get("result")
        if isinstance(result, dict) and "content" in result:
            result["content"] = _safe_observation_content(result["content"])
    return safe


def receipt_owner(state):
    binding = state.get("_objective_delegation")
    return binding["parent"] if binding is not None else state


def require_delegation(state, *, tree=None):
    """Transport refresh is not authorization to continue an old delegation."""
    binding = state.get("_objective_delegation")
    if binding is None:
        return
    parent = binding["parent"]
    if (
        parent.get("_session_deleted")
        or parent.get("_current_turn_uid") != binding["turn_id"]
        or (parent.get("session_id") or parent.get("id")) != binding["session_id"]
    ):
        raise ObjectiveRuntimeError("revision_conflict", "delegation turn was superseded")
    storage = storage_for_state(parent)
    if storage is not binding["storage"]:
        raise ObjectiveRuntimeError("revision_conflict", "delegation storage authority changed")
    if tree is None:
        tree = storage.runtime(binding["session_id"]).resume()
    elif tree.session_id != binding["session_id"]:
        raise ObjectiveRuntimeError("revision_conflict", "delegation snapshot belongs to another session")
    if binding.get("primary_authority") is not None:
        from tars.agentic.primary.primary_authority import authority_stamp
        if authority_stamp(parent, tree, binding.get("scope_root_id")) != binding["primary_authority"]:
            raise ObjectiveRuntimeError("revision_conflict", "delegation request/policy scope changed")
    elif tree.revision != binding["revision"]:
        raise ObjectiveRuntimeError("revision_conflict", "delegation objective revision changed")
    _trusted_turn(parent, tree, binding["turn_id"])
    users = [entry for entry in parent.get("history", []) if isinstance(entry, dict)
             and entry.get("role") == "user" and entry.get("turn_uid") == binding["turn_id"]]
    if users != [binding["user_record"]]:
        raise ObjectiveRuntimeError("missing_turn_record", "delegation original record changed")


def capture_origin(state, call_id, *, allow_pending_answer_only=False, primary_context=False):
    require_delegation(state)
    storage = storage_for_state(state)
    if storage is None:
        return None
    sid, uid = state.get("session_id") or state.get("id"), state.get("_current_turn_uid")
    if not isinstance(sid, str) or not isinstance(uid, str) or not call_id:
        raise ObjectiveRuntimeError(
            "missing_turn_identity", "result origin needs session/turn/call",
        )
    tree = storage.runtime(sid).resume()
    pending_answer_only = False
    if not tree.mutation_allowed and allow_pending_answer_only:
        from tars.agentic.objective.objective_admission import pending_answer_only_turn

        pending_answer_only = pending_answer_only_turn(state, tree)
    if (not tree.mutation_allowed and not pending_answer_only
            and not tree.has_deferred_successor(uid)):
        raise ObjectiveRuntimeError("pending_interpretation", "result origin needs resolved intake")
    _trusted_turn(state, tree, uid)
    root_id = (state.get("_objective_delegation") or {}).get(
        "scope_root_id", tree.focused_root_id,
    )
    origin = {
        "session_id": sid, "turn_id": uid, "call_id": call_id,
        "revision": tree.revision, "root_id": root_id,
    }
    if primary_context:
        from tars.agentic.primary.primary_authority import authority_stamp
        stamp = authority_stamp(receipt_owner(state), tree, root_id)
        if stamp is not None:
            origin.update(primary_context=True, primary_authority=stamp, scope_root_id=root_id)
            from tars.turn_steering import steering_ids

            origin["steering_message_ids"] = steering_ids(receipt_owner(state))
    if pending_answer_only:
        origin["pending_answer_only"] = True
    return origin


def capture_batch(state, batch):
    if state is None or not batch:
        return
    from tars.agentic.objective.objective_runtime import observation_tools_for_state

    observation_only = all(
        name in observation_tools_for_state(state) - {"RequestToolPack"}
        for _, name, _ in batch
    )
    origin = capture_origin(
        state, batch[0][0], allow_pending_answer_only=observation_only,
        primary_context=(state.get("_objective_delegation") or {}).get("primary_authority")
        is not None,
    )
    if origin is None:
        return
    origins = state.setdefault("_objective_result_origins", {})
    for call_id, name, args in batch:
        record = safe_origin({
            **origin, "call_id": call_id, "name": name, "arguments": deepcopy(args),
            "arguments_digest": argument_digest(args),
        })
        previous = origins.get(call_id)
        if previous is not None:
            if any(
                previous.get(key) != record[key]
                for key in ("session_id", "turn_id", "call_id", "name", "arguments_digest")
            ):
                raise ObjectiveRuntimeError("invalid_operation", "result call identity reused")
            accepted = _mutation_revision(state, [(call_id, name, args)], [previous])
            require_origin(state, previous, accepted_revision=accepted)
            continue
        origins[call_id] = record


def require_origin(state, origin, *, accepted_revision=None, tree=None):
    require_delegation(state, tree=tree)
    storage = storage_for_state(state)
    if storage is None:
        return None
    sid = state.get("session_id") or state.get("id")
    if (
        not isinstance(origin, dict) or origin.get("session_id") != sid
        or not isinstance(origin.get("turn_id"), str) or not origin.get("call_id")
        or type(origin.get("revision")) is not int
    ):
        raise ObjectiveRuntimeError("missing_result_origin", "durable result origin unavailable")
    if tree is None:
        tree = storage.runtime(sid).resume()
    elif tree.session_id != sid:
        raise ObjectiveRuntimeError("revision_conflict", "result snapshot belongs to another session")
    pending_answer_only = False
    if (origin.get("pending_answer_only") is True
            and accepted_revision in (None, origin["revision"])):
        from tars.agentic.objective.objective_admission import pending_answer_only_turn

        pending_answer_only = pending_answer_only_turn(state, tree)
    if (not tree.mutation_allowed and not pending_answer_only
            and not tree.has_deferred_successor(origin["turn_id"])):
        raise ObjectiveRuntimeError(
            "pending_interpretation", "result acceptance needs resolved intake",
        )
    _trusted_turn(state, tree, origin["turn_id"])
    if state.get("_current_turn_uid") != origin["turn_id"]:
        raise ObjectiveRuntimeError("revision_conflict", "result belongs to a superseded turn")
    expected = origin["revision"] if accepted_revision is None else accepted_revision
    permitted_planning_change = False
    if origin.get("primary_context") is True:
        from tars.agentic.primary.primary_authority import authority_stamp
        permitted_planning_change = (
            authority_stamp(receipt_owner(state), tree, origin.get("scope_root_id"))
            == origin.get("primary_authority")
        )
        if not permitted_planning_change:
            raise ObjectiveRuntimeError(
                "revision_conflict", "result request/policy scope changed",
            )
    if tree.revision != expected and not permitted_planning_change:
        raise ObjectiveRuntimeError(
            "revision_conflict", "result belongs to an older objective revision",
        )
    publish_compatibility_view(state, tree)
    return tree


def require_approved_model_origin(state):
    storage = storage_for_state(state)
    if storage is None:
        return
    origin = state.get("_objective_model_origin")
    sid = state.get("session_id") or state.get("id")
    approval_uid = state.get("_current_turn_uid")
    if (not isinstance(origin, dict) or origin.get("session_id") != sid
            or not isinstance(origin.get("turn_id"), str)
            or type(origin.get("revision")) is not int
            or not isinstance(approval_uid, str)
            or origin["turn_id"] == approval_uid):
        raise ObjectiveRuntimeError("missing_result_origin", "approved tool origin is unavailable")
    tree = storage.runtime(sid).resume()
    _trusted_turn(state, tree, origin["turn_id"])
    _trusted_turn(state, tree, approval_uid)
    from tars.agentic.objective.objective_state import ChangeSet, RecordTurn, ResolveInterpretation

    receipts = [receipt for receipt in tree.history if receipt.revision > origin["revision"]]
    if not receipts or receipts[-1].revision != tree.revision:
        raise ObjectiveRuntimeError("revision_conflict", "objective changed during tool approval")
    for receipt in receipts:
        operation = receipt.operation
        actions = (operation.action.actions if isinstance(operation.action, ChangeSet)
                   else [operation.action])
        if operation.source.turn_id != approval_uid or not actions or any(
            not isinstance(action, RecordTurn)
            and not (
                isinstance(action, ResolveInterpretation)
                and action.resolution == "continuation" and action.revision is None
                and not action.changes and not action.superseded_interpretation_ids
            ) for action in actions
        ):
            raise ObjectiveRuntimeError(
                "revision_conflict", "objective changed during tool approval",
            )


def _mutation_revision(state, batch, origins, *, tree=None):
    """Only an exact contiguous receipt chain can advance the dispatch revision."""
    storage = storage_for_state(state)
    if tree is None:
        tree = storage.runtime(origins[0]["session_id"]).resume()
    start = origins[0]["revision"]
    if tree.revision == start:
        return start
    receipts = [r for r in tree.history if start < r.revision <= tree.revision]
    if len(receipts) != len(batch):
        return start
    from tars.agentic.objective.objective_state import Source
    from tars.agentic.objective.objective_tool_contract import TreeUpdate

    for index, ((call_id, name, args), origin, receipt) in enumerate(zip(batch, origins, receipts)):
        if name == "UpdateObjectiveTree":
            from tars.agentic.objective.objective_acceptance import prepare_update

            expected, _ = prepare_update(
                TreeUpdate.model_validate(args), storage, tree,
                Source(turn_id=origin["turn_id"], call_id=call_id), state,
            )
        elif name == "NewPrDelivery" and storage.deliveries is not None:
            from tars.agentic.pull_requests.delivery_completion import completion_operation
            from tars.agentic.pull_requests.delivery_journal import digest

            snapshot = storage.deliveries.load(tree.session_id)
            key = digest([tree.session_id, origin["turn_id"], call_id])
            delivery = snapshot.journal.deliveries.get(key) if snapshot else None
            from tars.agentic.pull_requests.delivery_verification import validate_arguments

            if delivery is None or delivery.origin.arguments != validate_arguments(
                args, delivery.repository_path,
            ):
                return start
            expected = completion_operation(tree.session_id, delivery)
        else:
            return start
        if receipt.revision != start + index + 1 or receipt.operation != expected:
            return start
    return tree.revision


def preserve_observation(state, result, origin, reason):
    state = receipt_owner(state)
    observation = safe_observations([{
        "observed_at": time(), "origin": origin,
        "result": result, "reason": reason,
    }])[0]
    state.setdefault("_objective_result_observations", []).append(observation)
    journal = state.get("_session_journal")
    if callable(journal):
        journal({"kind": "objective_result_observation", **observation})
    checkpoint = state.get("_session_checkpoint")
    if callable(checkpoint):
        checkpoint()


def _accept_result_batch(state, batch, results, *, stored_origins=False):
    """Validate a publication batch against one fresh snapshot, returning that snapshot."""
    if state is None or storage_for_state(state) is None or not results:
        return None
    from tars.agentic.tools.tool_execution_status import server_nonexecuted_ids
    from tars.execution_approval import verified_nonexecuted

    result_by_id = {result["tool_call_id"]: result for result in results}
    server_rejected = server_nonexecuted_ids(state, batch, result_by_id)
    ordinary = [call for call in batch if call[0] not in server_rejected
                and not verified_nonexecuted(state, call, result_by_id.get(call[0], {}))]
    if len(ordinary) != len(batch):
        if ordinary:
            return _accept_result_batch(
                state, ordinary, [result_by_id[call[0]] for call in ordinary],
                stored_origins=stored_origins,
            )
        return None
    by_id = state.get("_objective_result_origins") or {}
    origins = [by_id.get(call_id) for call_id, _, _ in batch]
    if not batch:
        raise ObjectiveRuntimeError("missing_result_origin", "result batch unavailable")
    for (call_id, name, args), origin in zip(batch, origins):
        if isinstance(origin, dict) and (
            origin.get("call_id") != call_id or origin.get("name") != name
            or not isinstance(origin.get("arguments_digest"), str)
            or (not stored_origins and origin["arguments_digest"] != argument_digest(args))
        ):
            origins = [None]
            break
    try:
        storage = storage_for_state(state)
        tree = storage.runtime(state.get("session_id") or state.get("id")).resume()
        # A planning phase and its execution phase have distinct dispatch revisions.
        groups = {}
        for call, origin in zip(batch, origins):
            revision = origin.get("revision") if isinstance(origin, dict) else None
            key = revision if type(revision) is int else None
            calls, bindings = groups.setdefault(key, ([], []))
            calls.append(call)
            bindings.append(origin)
        for key, (calls, bindings) in groups.items():
            revision = (
                _mutation_revision(state, calls, bindings, tree=tree) if key is not None else None
            )
            for origin in bindings:
                require_origin(state, origin, accepted_revision=revision, tree=tree)
    except (ObjectiveRuntimeError, ValueError) as exc:
        for result in results:
            if result.get("objective_stale"):
                continue
            preserve_observation(state, result, by_id.get(result.get("tool_call_id")), str(exc))
            content = str(result.get("content") or "")
            result.update({
                "content": content if content.startswith("ERROR:") else (
                    "BLOCKED: stale Objective Tree result retained as historical receipt; "
                    "not accepted as current evidence. Refresh authority; "
                    "do not replay side effects."
                ),
                "objective_stale": True,
            })
        return None
    return tree


def promote_results(state, batch, results, *, stored_origins=False):
    _accept_result_batch(state, batch, results, stored_origins=stored_origins)
    return results


def fenced_call_llm(state, **kwargs):
    from tars.agentic.turn.turn_llm import _call_llm_with_retries

    return call_model_with_origin(_call_llm_with_retries, state, **kwargs)


def execute_fenced_batch(execute, batch, cwd, on_progress, state=None, turn_ref=None):
    if state is not None:
        model_origin = state.get("_objective_model_origin")
        if model_origin is not None:
            try:
                require_origin(state, model_origin)
            except ObjectiveRuntimeError:
                from tars.agentic.tools.tool_execution_status import server_nonexecuted_result
                from tars.turn_steering import steering_pending

                if not steering_pending(state) or state.get("_executing_approved_pending_batch"):
                    raise
                return [server_nonexecuted_result(
                    state, call_id, "BLOCKED: new user steering requires a model step; no operation executed.",
                ) for call_id, _, _ in batch]
    capture_batch(state, batch)
    step_block = objective_step_admission(state, batch)
    if step_block is not None:
        return promote_results(state, batch, execute_step_blocked_batch(
            step_block, execute, batch, cwd, on_progress, state, turn_ref,
        ))
    if state is not None:
        from tars.agentic.tools.interrupted_local_calls import note_started_calls

        started = note_started_calls(state, batch)
        journal = state.get("_session_journal")
        if callable(journal) and (started or storage_for_state(state) is not None):
            journal({"kind": "objective_result_dispatch", "call_ids": [call[0] for call in batch]})
    if state is not None:
        state["_objective_serial_batch"] = all(
            name == "UpdateObjectiveTree" for _, name, _ in batch
        ) and len(batch) > 1
    try:
        results = execute(batch, cwd, on_progress, state, turn_ref)
    finally:
        if state is not None:
            state.pop("_objective_serial_batch", None)
    return promote_results(state, batch, results)


def promote_remote_results(state, results):
    origins = state.setdefault("_objective_result_origins", {})
    for pending in state.get("_tool_calls_pending") or []:
        for call in pending:
            origin = call.get("objective_origin")
            if origin is not None:
                call_id = call["call_id"]
                if call_id in origins and origins[call_id] != origin:
                    raise ObjectiveRuntimeError("invalid_operation", "persisted origin mismatch")
                origins[call_id] = deepcopy(origin)
    batch = []
    for result in results:
        call_id = result["tool_call_id"]
        origin = origins.get(call_id) or {}
        batch.append((call_id, origin.get("name", ""), origin.get("arguments", {})))
    return promote_results(state, batch, results, stored_origins=True)


def record_tool_evidence_and_checkpoint(
    state, *, iteration, batch, tool_results, user_text="", recovered=False,
):
    from tars.agentic.context.replay_evidence import _record_current_tool_evidence_and_checkpoint
    from tars.agentic.tools.tool_execution_status import consume_server_nonexecuted_ids
    from tars.runtime_context import turn_scratch

    results = {result["tool_call_id"]: result for result in tool_results}
    published = turn_scratch(state).get("_published_siblings") or {}
    siblings = []
    for call in batch:
        cid = call[0]
        if cid in published:
            original = published.pop(cid)
            if original is results.get(cid) and not original.get("objective_stale"):
                siblings.append(call)
    if siblings:
        consume_server_nonexecuted_ids(state, siblings, results)
        settled_ids = {call[0] for call in siblings}
        batch = [call for call in batch if call[0] not in settled_ids]
        tool_results = [result for result in tool_results if result["tool_call_id"] not in settled_ids]
        if not batch:
            return
    snapshot_ids = {
        call_id for call_id, name, _ in batch if name == "GetPullRequestSnapshot" and call_id in results
    }
    checkpointed = set()
    if recovered:
        # The evidence journal can still contain the inbox receipt it just settled.
        turn_id = state.get("_current_turn_id")
        names = {call_id: name for call_id, name, _ in batch}
        entries = (state.get("_tool_evidence_by_turn") or {}).get(str(turn_id)) or []
        checkpointed = {
            entry["call_id"] for entry in entries
            if isinstance(entry, dict)
            and entry.get("call_id") in results and entry.get("turn_id") == turn_id
            and entry.get("name") == names.get(entry["call_id"]) and not entry.get("inherited")
            and entry.get("execution_status") != "unknown"
        }
        batch = [call for call in batch if call[0] not in checkpointed]
        tool_results = [result for result in tool_results if result["tool_call_id"] not in checkpointed]

    # Publication gets one fresh authoritative snapshot, never a dispatch-time cache.
    tree = _accept_result_batch(state, batch, tool_results)
    accepted = [
        call for call in batch
        if call[0] in results and not results[call[0]].get("objective_stale")
    ]
    stale_snapshots = {
        call_id for call_id in snapshot_ids - checkpointed if results[call_id].get("objective_stale")
    }
    if stale_snapshots:
        from tars.agentic.pull_requests.pr_review_profile import release_stale_review_snapshots

        release_stale_review_snapshots(state, stale_snapshots)

    from tars.agentic.objective.objective_acceptance import record_acceptances
    from tars.execution_approval import verified_nonexecuted

    nonexecuted_ids = consume_server_nonexecuted_ids(state, accepted, results) | frozenset(
        call[0] for call in accepted if verified_nonexecuted(state, call, results[call[0]])
    )
    record_acceptances(state, [results[call[0]] for call in accepted
                               if call[0] not in nonexecuted_ids], tree=tree)
    if recovered:
        from tars.agentic.pull_requests.pr_review_profile import restore_recovered_pr_snapshot

        restore_recovered_pr_snapshot(
            state, [call for call in accepted if call[0] not in nonexecuted_ids],
        )
    if accepted or not (checkpointed or stale_snapshots):
        _record_current_tool_evidence_and_checkpoint(
            state, iteration=iteration, batch=accepted,
            tool_results=[results[call[0]] for call in accepted], user_text=user_text,
            nonexecuted_ids=nonexecuted_ids,
        )
    published_snapshots = (snapshot_ids - checkpointed) & (
        stale_snapshots | {call[0] for call in accepted}
    )
    settled_snapshots = (checkpointed & snapshot_ids) | {
        call_id for call_id in published_snapshots if results[call_id].get("execution_status") != "unknown"
    }
    if settled_snapshots and state.get("_pending_pr_review_pushes"):
        from tars.server.remote_tool_inbox_state import retire_review_snapshots

        retire_review_snapshots(state, settled_snapshots)
