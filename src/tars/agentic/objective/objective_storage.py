"""Objective Tree storage: a local directory by default, Azure Blob when configured."""
from __future__ import annotations

import os
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import ObjectiveState


class ObjectiveStorage:
    def __init__(
        self, store, checkpoints, container=None, deliveries=None, acceptances=None,
    ):
        self.store = store
        self.checkpoints = checkpoints
        from tars.agentic.objective.objective_acceptance_store import BlobAcceptanceStore
        from tars.agentic.pull_requests.delivery_journal import BlobDeliveryJournalStore

        self.acceptances = acceptances if acceptances is not None else (
            BlobAcceptanceStore(container) if container is not None else None
        )
        self.deliveries = deliveries if deliveries is not None else (
            BlobDeliveryJournalStore(container) if container is not None else None
        )

    def runtime(self, session_id: str):
        from tars.agentic.objective.objective_checkpoint_runtime import CheckpointedObjectiveRuntime

        return CheckpointedObjectiveRuntime(self.store, self.checkpoints, session_id)


def _azure_container(url: str):
    parsed = urlparse(url)
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment
        or parsed.username or parsed.password or "-secondary." in parsed.hostname
        or len(parsed.path.strip("/").split("/")) != 1 or not parsed.path.strip("/")
    ):
        raise ValueError("TARS_OBJECTIVE_CONTAINER_URL must name a primary HTTPS container")
    try:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import ContainerClient
    except ImportError as exc:
        raise ValueError(
            "TARS_OBJECTIVE_CONTAINER_URL needs the objective-blob extra: "
            "pip install 'tars[objective-blob]'"
        ) from exc

    from tars.agentic.objective.objective_blob_container import AzureBlobContainer

    credential = DefaultAzureCredential()
    client = ContainerClient.from_container_url(
        url, credential=credential, retry_total=0, retry_to_secondary=False,
        connection_timeout=10, read_timeout=30,
    )
    try:
        client.get_container_properties()
    except Exception:
        client.close()
        credential.close()
        raise
    return AzureBlobContainer(client)


def objective_storage_dir(environ=None) -> Path:
    env = os.environ if environ is None else environ
    configured = env.get("TARS_OBJECTIVE_DIR", "").strip()
    return Path(configured).expanduser() if configured else Path.home() / ".tars" / "objectives"


def create_objective_storage(environ=None) -> ObjectiveStorage | None:
    """Store objectives under TARS_OBJECTIVE_DIR (default ~/.tars/objectives).

    TARS_OBJECTIVE_CONTAINER_URL selects an existing primary HTTPS Azure Blob
    container instead, through Azure SDK identity credentials (no SAS, no
    provisioning, no automatic write retries). TARS_OBJECTIVE_STORAGE_ENABLED=false
    turns Objective Tree storage off.
    """
    env = os.environ if environ is None else environ
    enabled = env.get("TARS_OBJECTIVE_STORAGE_ENABLED", "").strip().lower()
    url = env.get("TARS_OBJECTIVE_CONTAINER_URL", "").strip()
    if enabled not in {"", "true", "false"}:
        raise ValueError("TARS_OBJECTIVE_STORAGE_ENABLED must be true or false")
    if enabled == "false":
        if url:
            raise ValueError("remove TARS_OBJECTIVE_CONTAINER_URL before opting out")
        return None
    from tars.agentic.objective.objective_blob_container import LocalBlobContainer
    from tars.agentic.objective.objective_blob_store import BlobObjectiveStateStore
    from tars.agentic.objective.objective_checkpoint import BlobObjectiveCheckpointStore

    container = _azure_container(url) if url else LocalBlobContainer(objective_storage_dir(env))
    return ObjectiveStorage(
        BlobObjectiveStateStore(container), BlobObjectiveCheckpointStore(container), container,
    )


@lru_cache(maxsize=1)
def objective_storage() -> ObjectiveStorage | None:
    return create_objective_storage()


def storage_for_state(state):
    provider = state.get("_objective_storage_provider")
    return provider() if callable(provider) else objective_storage()


@dataclass(frozen=True)
class _ObjectiveAuthority:
    state: object
    storage: object
    stores: tuple
    session_id: object
    binding: object
    turn_identity: tuple
    records: tuple


def _authority_records(state):
    return [
        entry for entry in state.get("history", [])
        if isinstance(entry, dict) and entry.get("role") == "user"
    ] + [
        entry for entry in state.get("turns", [])
        if isinstance(entry, dict)
        and entry.get("turn_uid") == state.get("_current_turn_uid")
    ]


@contextmanager
def objective_authority(state, storage, expected=None):
    """Fence durable writes and cache publication, never model inference.

    A token captures the original turn records before inference. Reusing it
    requires the same live dictionary, storage, turn identity and record bytes.
    Standalone dictionaries retain their existing persistence compatibility.
    """
    from tars.server.session_store import session_persistence_authority

    with session_persistence_authority(state) as allowed:
        if not allowed:
            raise ObjectiveRuntimeError("stale_session", "session was deleted or replaced")
        records = _authority_records(state)
        sid = state.get("session_id") or state.get("id")
        identity = (state.get("_current_turn_uid"), state.get("_current_turn_id"))
        stores = (storage.store, storage.checkpoints, storage.deliveries)
        current_storage = storage_for_state(state)
        # Standalone adapters historically return fresh wrappers over the same
        # stores. Attached live sessions require the exact process storage.
        bound = state.get("_session_persistence_binding") is not None
        if current_storage is None or (
            bound and current_storage is not storage
        ) or any(left is not right for left, right in zip(stores, (
            current_storage.store, current_storage.checkpoints, current_storage.deliveries,
        ))):
            raise ObjectiveRuntimeError("stale_session", "objective storage changed")
        if expected is not None and (
            expected.state is not state or (bound and expected.storage is not storage)
            or any(left is not right for left, right in zip(expected.stores, stores))
            or expected.session_id != sid
            or expected.binding is not state.get("_session_persistence_binding")
            or expected.turn_identity != identity
            or len(expected.records) != len(records)
            or any(original is not current or snapshot != current
                   for (original, snapshot), current in zip(expected.records, records))
        ):
            raise ObjectiveRuntimeError("stale_session", "original objective turn changed")
        yield expected or _ObjectiveAuthority(
            state, storage, stores, sid, state.get("_session_persistence_binding"), identity,
            tuple((entry, deepcopy(entry)) for entry in records),
        )


def intake_objective_turn(
    state, user_text: str, *, primary_identity=None,
) -> ObjectiveState | None:
    """Record the primary user turn and commit its admission receipt."""
    storage = storage_for_state(state)
    if storage is None:
        return
    sid = state.get("session_id") or state.get("id")
    uid = state.get("_current_turn_uid")
    if not isinstance(sid, str) or not sid.strip() or not isinstance(uid, str) or not uid.strip():
        raise ObjectiveRuntimeError(
            "missing_turn_identity", "durable intake needs session and turn UUID",
        )
    with objective_authority(state, storage):
        if primary_identity is not None and primary_identity != tuple(state.get(key) for key in (
            "_current_turn_uid", "_current_turn_id", "_turn_token",
        )):
            raise ObjectiveRuntimeError("stale_session", "primary user turn was replaced")
        from tars.agentic.pull_requests.tree_pr_delivery import recover_delivery

        recover_delivery(state, storage, sid)
        matches = [
            entry for entry in state.get("history", [])
            if isinstance(entry, dict) and entry.get("role") == "user"
            and entry.get("turn_uid") == uid
        ]
        if len(matches) != 1 or not isinstance(matches[0].get("content"), str):
            raise ObjectiveRuntimeError(
                "missing_turn_record", "durable intake needs original user record",
            )
        if matches[0]["content"] != user_text:
            raise ObjectiveRuntimeError("missing_turn_record", "primary user source changed")
        from tars.agentic.objective.objective_interpretation_recovery import (
            interpretation_recovery_context,
        )
        from tars.agentic.objective.objective_state import RecordTurn

        runtime = storage.runtime(sid)
        checkpoint = storage.checkpoints.load(sid)
        if checkpoint is not None and checkpoint.pending.phase != "settled":
            operation = checkpoint.pending.operation
            if operation.source.turn_id != uid:
                from tars.agentic.objective.objective_abandoned_intake import recover_abandoned_checkpoint

                if not recover_abandoned_checkpoint(state, storage, runtime, checkpoint, uid):
                    raise ObjectiveRuntimeError(
                        "pending_checkpoint", "recover the prior operation first",
                    )
            elif not isinstance(operation.action, RecordTurn):
                tree = storage.store.load(sid)
                if tree is None:
                    raise ObjectiveRuntimeError(
                        "pending_checkpoint", "semantic tree is unavailable",
                    )
                if operation.source.call_id is not None:
                    from tars.agentic.objective.objective_tool import mutation_recovery_context

                    context = mutation_recovery_context(
                        state, tree, operation, checkpoint.pending.tool_call,
                    )
                else:
                    if (operation.intake_transition or {}).get("primary_turn") is True:
                        from tars.agentic.primary.primary_turn_scope import primary_recovery_context

                        context = primary_recovery_context(state, tree, operation)
                    else:
                        context = interpretation_recovery_context(state, tree, operation)
                runtime.resume(context)
        from tars.agentic.objective.objective_abandoned_intake import settle_abandoned_intakes
        from tars.agentic.primary.primary_request_provenance import user_record_source_kind

        runtime.intake(
            uid, matches[0]["content"], primary_agent=True,
            source_kind=user_record_source_kind(matches[0]),
        )
        committed = settle_abandoned_intakes(state, runtime, uid)
        item = next(item for item in committed.interpretations.values()
                    if item.source.turn_id == uid)
        from tars.agentic.objective.objective_intake_cache import publish_objective_focus
        from tars.agentic.objective.objective_successor_context import selected_question_option
        from tars.agentic.primary.primary_turn_scope import (
            primary_admission_operation,
            primary_recovery_context,
            primary_scope_receipt,
            publish_primary_scope,
        )

        if primary_scope_receipt(committed, uid) is None:
            from tars.agentic.objective.objective_selected_action import selected_action_choice

            choice = selected_action_choice(state, item, uid)
            from tars.agentic.objective.objective_approval_intake import approved_tool_intake

            approval = approved_tool_intake(state, {}, committed, item, uid)
            question_option = selected_question_option(state, item)
            operation = primary_admission_operation(
                committed, item, new_goal=choice is not None and choice[1] == "new_goal",
                continuation=choice is not None and choice[1] == "continuation",
                selected_action=choice, state=state,
                approval_call_id=(
                    state["pending_tool"]["id"] if approval is not None else None
                ),
                question_option=question_option,
            )
            if choice is not None and choice[1] == "new_goal":
                operation.intake_transition["selected_new_goal"] = True
            if choice is not None and choice[1] == "continuation":
                operation.intake_transition["selected_continuation"] = True
            if choice is not None and choice[1] is not None:
                operation.intake_transition["selected_scope"] = choice[1]
            committed = runtime.commit(
                operation, primary_recovery_context(state, committed, operation),
            )
        publish_objective_focus(state, committed)
        publish_primary_scope(state, committed)
        return committed


def record_primary_user_turn(
    state, user_text: str, *, record_source=True,
) -> ObjectiveState | None:
    """Live entry point for every user turn."""
    identity = tuple(state.get(key) for key in (
        "_current_turn_uid", "_current_turn_id", "_turn_token",
    ))
    users = [
        entry for entry in state.get("history") or []
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == state.get("_current_turn_uid")
    ]
    if (record_source and len(users) == 1 and users[0].get("content") == user_text
            and isinstance(users[0].get("turn_uid"), str) and users[0]["turn_uid"]):
        from tars.agentic.primary.primary_request_provenance import register_primary_source

        register_primary_source(state, users[0])
    if identity != tuple(state.get(key) for key in (
        "_current_turn_uid", "_current_turn_id", "_turn_token",
    )):
        raise ObjectiveRuntimeError("stale_session", "primary user turn was replaced")
    if storage_for_state(state) is None:
        from hashlib import sha256
        from uuid import uuid4

        uid = state.setdefault("_current_turn_uid", str(uuid4()))
        state["_primary_turn_scope"] = {
            "turn_uid": uid, "turn_id": state.get("_current_turn_id"),
            "request_sha256": sha256(user_text.encode()).hexdigest(),
            "prior_instructions": [], "previous_step_id": None,
            "constraints_selected": True,
        }
        for key in ("_semantic_transition", "_conversation_transition",
                    "_review_task", "_pr_review_execution"):
            state.pop(key, None)
        return None
    if len(users) != 1 or users[0].get("content") != user_text:
        raise ObjectiveRuntimeError(
            "missing_turn_record", "primary request differs from its source",
        )
    return intake_objective_turn(state, user_text, primary_identity=identity)
