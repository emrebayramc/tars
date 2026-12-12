"""Read-only delivery observations; never manufacture a write or validation receipt."""

from __future__ import annotations

import json

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_tool import _trusted_turn
from tars.agentic.pull_requests.delivery_execution import now
from tars.agentic.pull_requests.delivery_journal import DeliveryStage, digest
from tars.agentic.pull_requests.delivery_verification import PR_FIELDS, SHA, check, commands
from tars.agentic.workspace.checkout_executor import (
    CheckoutUnavailableError,
    run_checkout_command,
    uses_remote_checkout,
)

# Only these current-state checks can replace absent execution receipts.
REPEATABLE = frozenset(
    {
        "local_head",
        "remote_head",
        "pr_head",
        "final_head",
        "working_tree",
        "commit_paths",
    }
)
WRITES = frozenset({"stage", "commit", "push", "pr_create"})


def receipt_output(stage):
    receipt = stage.receipt
    check(
        stage.phase == "settled"
        and isinstance(receipt, dict)
        and type(receipt.get("returncode")) is int
        and receipt["returncode"] == 0
        and isinstance(receipt.get("stdout"), str)
        and isinstance(receipt.get("stderr"), str)
        and bool(stage.finished_at)
        and digest(receipt) == stage.receipt_digest,
        "unverified stage receipt",
    )
    return receipt["stdout"].rstrip("\r\n")


def effective_stages(delivery):
    stages = dict(delivery.stages)
    for name in REPEATABLE:
        observation = delivery.observations.get(name)
        original = stages.get(name)
        if observation is not None and (original is None or original.receipt is None):
            stages[name] = observation
    return stages


def reconcile_delivery(state, storage, snapshot, delivery_id):
    delivery = snapshot.journal.deliveries[delivery_id]
    sid = snapshot.journal.session_id
    check(
        delivery.id == digest([sid, delivery.origin.turn_id, delivery.origin.call_id]),
        "delivery origin identity mismatch",
    )
    check(delivery.origin.name == "NewPrDelivery", "delivery origin tool mismatch")
    tree = storage.store.load(sid)
    _trusted_turn(state, tree, delivery.origin.turn_id)
    check(not uses_remote_checkout(state), "read-only reconciliation needs the local checkout")
    check(delivery.executor_id.startswith("local:"), "checkout executor identity unavailable")
    a = delivery.origin.arguments
    check(
        a.get("repository_path") == delivery.repository_path
        and a.get("delivery_node_id") == delivery.node.id
        and a.get("expected_revision") == delivery.expected_revision,
        "delivery origin linkage mismatch",
    )
    base = commands(delivery)
    outputs = {}
    for name, stage in delivery.stages.items():
        if name in base:
            check(stage.argv == base[name], "receipt command identity mismatch")
        if stage.receipt is not None:
            outputs[name] = receipt_output(stage)
    # Historical checks cannot be reconstructed from today's checkout.
    required = set(base) - REPEATABLE - WRITES - {"pr_create"}
    check(required <= outputs.keys(), "receipt recovery blocked: historical receipts incomplete")

    def observe(name, argv):
        nonlocal snapshot, delivery
        record = DeliveryStage(argv=argv, started_at=now())
        try:
            receipt = run_checkout_command(argv, delivery.repository_path, state, timeout=30)
        except CheckoutUnavailableError as exc:
            raise ObjectiveRuntimeError("unsupported_executor", str(exc)) from exc
        record.receipt = receipt
        record.receipt_digest = digest(receipt)
        record.finished_at = now()
        record.phase = "settled"
        delivery.observations[name] = record
        snapshot = storage.deliveries.write(snapshot.journal, snapshot.token)
        delivery = snapshot.journal.deliveries[delivery_id]
        return receipt_output(record)

    # Confirm the observation target before looking at effects.
    for name in ("workspace", "repository", "origin", "checkout_branch"):
        observed = observe("inspect_" + name, base[name])
        check(observed == outputs[name], "reconciliation checkout/repository identity changed")
    head = observe("local_head", base["local_head"])
    check(bool(SHA.fullmatch(head)), "reconciliation SHA invalid")
    observe("remote_head", base["remote_head"])
    url = outputs.get("pr_create")
    if url is None:
        repo = json.loads(outputs["repository"])["nameWithOwner"]
        # Multiple or absent candidates are observations, never proof of creation.
        observe(
            "inspect_pr_candidates",
            [
                "gh",
                "pr",
                "list",
                "--repo",
                repo,
                "--state",
                "all",
                "--head",
                a["head_ref"],
                "--base",
                a["base_ref"],
                "--limit",
                "100",
                "--json",
                PR_FIELDS,
            ],
        )
    else:
        plan = commands(delivery, head, url)
        for name in ("pr_head", "final_head", "working_tree", "commit_paths"):
            observe(name, plan[name])
    unknown = [name for name in WRITES if name not in outputs]
    if unknown:
        delivery.delivery_status = "unknown"
        delivery.error = "external observations recorded; write outcomes unresolved: " + ", ".join(
            sorted(unknown)
        )
        snapshot = storage.deliveries.write(snapshot.journal, snapshot.token)
    # Unknown writes can still be in flight. Observations do not settle them,
    # clear the pending journal, or authorize replay of any stage.
    return snapshot
