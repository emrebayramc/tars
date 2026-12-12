"""Journaled local delivery and receipt-only checkpoint recovery."""

from __future__ import annotations

import json

from tars.agentic.objective.objective_checkpoint import ObjectiveToolCall
from tars.agentic.objective.objective_intake_cache import publish_objective_focus
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_tool import _trusted_turn, tree_controls_read_only
from tars.agentic.pull_requests.delivery_boundary import record_verified_delivery_stage
from tars.agentic.pull_requests.delivery_completion import (
    completion_operation,
    delivery_recovery_context,
    validate_link,
    verified_facts,
)
from tars.agentic.pull_requests.delivery_execution import DeliveryExecution, executor_identity
from tars.agentic.pull_requests.delivery_journal import Delivery, DeliveryJournal, digest
from tars.agentic.pull_requests.delivery_verification import (
    SHA,
    check,
    check_preflight,
    commands,
    validate_arguments,
)
from tars.agentic.pull_requests.pr_usage_checkpoint import commit_reported_pr_usage
from tars.agentic.usage._usage import format_pr_footer, usage_checkpoint, usage_since_pr_checkpoint
from tars.agentic.usage.usage_state import snapshot_usage_state


def result(delivery):
    return json.dumps(
        {
            "status": "succeeded" if delivery.completion_status == "committed" else "blocked",
            "delivery_id": delivery.id,
            "delivery_node_id": delivery.node.id,
            "delivery_status": delivery.delivery_status,
            "objective_completion_status": delivery.completion_status,
            "expected_revision": delivery.expected_revision,
            "committed_revision": delivery.committed_revision,
            "error": delivery.error,
            **delivery.facts,
        }
    )


def complete_delivery(state, storage, snapshot, delivery_id):
    execution = DeliveryExecution(storage, snapshot, delivery_id, state)
    delivery = execution.delivery
    try:
        operation = completion_operation(snapshot.journal.session_id, delivery)
    except (ObjectiveRuntimeError, ValueError, KeyError, TypeError) as exc:
        raise ObjectiveRuntimeError("delivery_unknown", f"receipt recovery blocked: {exc}") from exc
    delivery.facts = verified_facts(delivery)
    delivery.delivery_status = "verified"
    execution.save()
    tree = storage.store.load(snapshot.journal.session_id)
    try:
        context = delivery_recovery_context(state, tree, operation, delivery.origin)
        committed = storage.runtime(tree.session_id).commit(
            operation, context, tool_call=delivery.origin
        )
    except ObjectiveRuntimeError as exc:
        if exc.status == "revision_conflict":
            execution.delivery.completion_status = "revision_conflict"
            execution.delivery.error = str(exc)
            execution.save()
        raise
    receipt = next(r for r in committed.history if r.operation == operation)
    delivery = execution.delivery
    delivery.completion_status = "committed"
    delivery.committed_revision = receipt.revision
    delivery.error = ""
    execution.snapshot.journal.active_id = None
    execution.save()
    publish_objective_focus(state, committed)
    if isinstance(delivery.reported_usage, dict):
        commit_reported_pr_usage(state, delivery.reported_usage)
    record_verified_delivery_stage(
        state, phase="pr_create", call_id=delivery.origin.call_id,
        label="NewPrDelivery",
    )
    return result(execution.delivery)


def recover_delivery(state, storage, sid):
    if storage.deliveries is None:
        return None
    snapshot = storage.deliveries.load(sid)
    if snapshot is None or snapshot.journal.active_id is None:
        return None
    delivery_id = snapshot.journal.active_id
    delivery = snapshot.journal.deliveries.get(delivery_id)
    if delivery is None:
        raise ObjectiveRuntimeError("delivery_unknown", "active delivery record missing")
    try:
        verified_facts(delivery)
    except (ObjectiveRuntimeError, ValueError, KeyError, TypeError):
        from tars.agentic.pull_requests.delivery_reconciliation import reconcile_delivery

        snapshot = reconcile_delivery(state, storage, snapshot, delivery_id)
    return complete_delivery(state, storage, snapshot, delivery_id)


def execute_tree_delivery(args, cwd, state, call_id):
    from tars.agentic.objective.objective_storage import storage_for_state

    if tree_controls_read_only(state):
        raise ObjectiveRuntimeError("restricted_tool", "delivery unavailable in read-only work")
    storage = storage_for_state(state)
    if storage is None or storage.deliveries is None:
        raise ObjectiveRuntimeError("storage_disabled", "durable delivery journal unavailable")
    uid, sid = state.get("_current_turn_uid"), state.get("session_id") or state.get("id")
    if (
        not isinstance(uid, str)
        or not uid.strip()
        or not isinstance(call_id, str)
        or not call_id.strip()
    ):
        raise ObjectiveRuntimeError("missing_turn_identity", "authenticated turn/call IDs required")
    arguments = validate_arguments(args, cwd)
    origin = ObjectiveToolCall(
        turn_id=uid, call_id=call_id, name="NewPrDelivery", arguments=arguments
    )
    delivery_id = digest([sid, uid, call_id])
    snapshot = storage.deliveries.load(sid)
    if snapshot and delivery_id in snapshot.journal.deliveries:
        previous = snapshot.journal.deliveries[delivery_id]
        if previous.origin != origin:
            raise ObjectiveRuntimeError(
                "invalid_operation", "delivery call reused with changed arguments"
            )
        if previous.completion_status == "committed":
            if isinstance(previous.reported_usage, dict):
                commit_reported_pr_usage(state, previous.reported_usage)
            return result(previous)
        return recover_delivery(state, storage, sid)
    if snapshot and snapshot.journal.active_id:
        raise ObjectiveRuntimeError("pending_delivery", "another delivery is unresolved")
    tree = storage.runtime(sid).require_execution_state()
    _trusted_turn(state, tree, uid)
    node = validate_link(tree, arguments["delivery_node_id"], arguments["expected_revision"])
    owner = executor_identity(state)
    usage_state = snapshot_usage_state(state)
    journal = snapshot.journal if snapshot else DeliveryJournal(session_id=sid)
    journal.active_id = delivery_id
    journal.deliveries[delivery_id] = Delivery(
        id=delivery_id,
        origin=origin,
        expected_revision=tree.revision,
        node=node,
        root_id=tree.focused_root_id,
        repository_path=arguments["repository_path"],
        executor_id=owner,
        body=arguments["body"] + "\n\n" + format_pr_footer(
            usage_since_pr_checkpoint(usage_state)
        ),
        reported_usage=usage_checkpoint(usage_state),
    )
    snapshot = storage.deliveries.write(journal, snapshot.token if snapshot else None)
    execution = DeliveryExecution(storage, snapshot, delivery_id, state)
    outputs = {}
    plan = commands(execution.delivery)
    for name in (
        "ref_head",
        "ref_base",
        "workspace",
        "repository",
        "origin",
        "initial_head",
        "checkout_branch",
        "unstaged",
        "staged",
        "untracked",
    ):
        outputs[name] = execution.run(name, plan[name])
    check_preflight(execution.delivery, outputs)
    for name in ("validation", "diff_check", "staged_diff_check", "post_validation_status"):
        outputs[name] = execution.run(name, plan[name])
    check_preflight(execution.delivery, outputs, after_validation=True)
    for name in ("stage", "commit", "local_head"):
        outputs[name] = execution.run(name, plan[name])
    head = outputs["local_head"]
    check(
        bool(SHA.fullmatch(head)) and head != outputs["initial_head"],
        "delivered SHA invalid or unchanged",
    )
    for name in ("push", "remote_head"):
        outputs[name] = execution.run(name, plan[name])
    check(
        outputs["remote_head"].split() == [head, f"refs/heads/{arguments['head_ref']}"],
        "remote branch SHA mismatch",
    )
    outputs["pr_create"] = execution.run("pr_create", plan["pr_create"])
    plan = commands(execution.delivery, outputs["local_head"], outputs["pr_create"])
    for name in ("pr_head", "final_head", "working_tree", "commit_paths"):
        outputs[name] = execution.run(name, plan[name])
    return complete_delivery(state, storage, execution.snapshot, delivery_id)


def execute_delivery_batch(batch, cwd, state):
    from tars.agentic.tools.tool_runtime import _execute_single_tool

    if len(batch) != 1:
        from tars.agentic.tools.tool_execution_status import server_nonexecuted_result

        return [
            server_nonexecuted_result(state, call_id, "BLOCKED: NewPrDelivery must execute alone.")
            for call_id, _, _ in batch
        ]
    call_id, name, args = batch[0]
    return [_execute_single_tool(call_id, name, args, cwd, state)]
