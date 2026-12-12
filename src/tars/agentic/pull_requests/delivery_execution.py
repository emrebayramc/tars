"""Write-ahead stage execution; restarted workers never resume external writes."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.pull_requests.delivery_boundary import record_verified_delivery_stage
from tars.agentic.pull_requests.delivery_journal import DeliveryStage, digest
from tars.agentic.workspace.checkout_executor import run_checkout_command, uses_remote_checkout


def now():
    return datetime.now(UTC).isoformat()


class DeliveryExecution:
    def __init__(self, storage, snapshot, delivery_id, state):
        self.storage = storage
        self.snapshot = snapshot
        self.delivery_id = delivery_id
        self.state = state
        self.deadline = time.monotonic() + 600

    @property
    def delivery(self):
        return self.snapshot.journal.deliveries[self.delivery_id]

    def save(self):
        self.snapshot = self.storage.deliveries.write(
            self.snapshot.journal,
            self.snapshot.token,
        )

    def run(self, stage, argv):
        if stage in self.delivery.stages:
            raise ObjectiveRuntimeError("delivery_unknown", "external stages cannot be replayed")
        tree = self.storage.runtime(self.snapshot.journal.session_id).require_execution_state()
        if (
            tree.revision != self.delivery.expected_revision
            or tree.nodes.get(self.delivery.node.id) != self.delivery.node
        ):
            raise ObjectiveRuntimeError("revision_conflict", "delivery scope changed")
        self.delivery.stages[stage] = DeliveryStage(argv=argv, started_at=now())
        self.save()
        self.delivery.stages[stage].phase = "attempting"
        self.save()
        remaining = int(self.deadline - time.monotonic())
        if remaining < 1:
            raise ObjectiveRuntimeError("delivery_unknown", "delivery deadline exceeded")
        # Only this acknowledged CAS owner executes. Exceptions leave attempting intact.
        receipt = run_checkout_command(
            argv,
            self.delivery.repository_path,
            self.state,
            timeout=remaining,
        )
        if (
            not isinstance(receipt, dict)
            or type(receipt.get("returncode")) is not int
            or not isinstance(receipt.get("stdout"), str)
            or not isinstance(receipt.get("stderr"), str)
        ):
            raise ObjectiveRuntimeError("delivery_unknown", "invalid executor receipt")
        recorded = self.delivery.stages[stage]
        recorded.receipt = receipt
        recorded.receipt_digest = digest(receipt)
        recorded.finished_at = now()
        recorded.phase = "settled"
        if receipt["returncode"] != 0:
            self.delivery.delivery_status = "unknown"
            self.delivery.error = f"stage {stage} returned {receipt['returncode']}"
        self.save()
        if receipt["returncode"] != 0:
            raise ObjectiveRuntimeError("delivery_unknown", self.delivery.error)
        if stage in {"push", "pr_create"}:
            record_verified_delivery_stage(
                self.state, phase=stage, call_id=self.delivery.origin.call_id,
                label="NewPrDelivery",
            )
        return receipt["stdout"].rstrip("\r\n")


def executor_identity(state):
    from tars.execution_policy import policy_for_state

    if policy_for_state(state).configured:
        raise ObjectiveRuntimeError(
            "unsupported_executor",
            "internal checkout needs exact future-command approval; no operation executed",
        )
    if uses_remote_checkout(state):
        # The existing remote leases explicitly allow replay after expiry. Never
        # send journaled writes over that transport until it supports durable fencing.
        raise ObjectiveRuntimeError(
            "unsupported_executor",
            "remote checkout leases are not durable non-replay claims",
        )
    return "local:" + uuid.uuid4().hex


def require_no_pending_delivery(storage, sid):
    if storage.deliveries is None:
        return
    snapshot = storage.deliveries.load(sid)
    if snapshot is not None and snapshot.journal.active_id is not None:
        raise ObjectiveRuntimeError(
            "pending_delivery",
            "recover the durable delivery journal before intake or execution",
        )
