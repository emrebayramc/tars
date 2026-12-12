"""Exact approval transitions and non-execution observations."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tars.execution_policy import Invocation, PolicyBinding


@dataclass(frozen=True)
class PublishedApproval:
    manifests: tuple[Invocation, ...]
    batch: list
    tool: dict
    tool_json: str


def _pending_matches(state: dict[str, Any], binding: PolicyBinding) -> bool:
    from tars.execution_policy import invocation

    batch, tool = state.get("_pending_batch"), state.get("pending_tool")
    if (
        not binding.pending
        or not isinstance(batch, list)
        or not isinstance(tool, dict)
        or len(batch) != len(binding.pending)
    ):
        return False
    try:
        for item, frozen in zip(batch, binding.pending):
            call_id, name, args = item
            if invocation(state, call_id, name, args, frozen.identity["cwd"]) != frozen:
                return False
        return any(
            tool.get("id") == call_id and tool.get("name") == name and tool.get("args") == args
            for call_id, name, args in batch
        )
    except (ValueError, TypeError, OSError):
        return False


def pending_approval_digests(state: dict[str, Any], *, owner_id: str) -> list[str]:
    from tars.execution_policy import binding_for_state

    binding = binding_for_state(state)
    if not binding or not binding.policy.configured or binding.scope != "parent" or state.get("user_id") != owner_id:
        return []
    manifests = binding.pending if _pending_matches(state, binding) else _retry_pending_manifests(state)
    return [manifest.digest for manifest in manifests]


def _retry_pending_manifests(state: dict[str, Any]) -> tuple[Invocation, ...]:
    from tars.execution_policy import invocation
    from tars.server.approval_admission_recovery import RETRY_MANIFESTS
    from tars.server.confirmation import current_tool_approval

    digests = state.get(RETRY_MANIFESTS)
    if not isinstance(digests, list) or not digests:
        return ()
    # These digests came from a frozen local approval, not from a portable export.
    # Recompile under the current policy and match the entire original invocation.
    approval = current_tool_approval(state, state.get("_current_turn_uid"))
    if approval is None:
        return ()
    tool, batch = approval
    try:
        manifests = tuple(invocation(state, call_id, name, args, tool["approval_cwd"])
                          for call_id, name, args in batch)
    except (ValueError, TypeError, OSError):
        return ()
    return manifests if [manifest.digest for manifest in manifests] == digests else ()


def mark_pending_approval_published(state: dict[str, Any]) -> None:
    """Only called after a fenced approval terminal was successfully published."""
    from tars.execution_policy import binding_for_state

    binding = binding_for_state(state)
    if binding and _pending_matches(state, binding):
        tool = state["pending_tool"]
        binding.published_pending = PublishedApproval(
            binding.pending,
            state["_pending_batch"],
            tool,
            json.dumps(tool, sort_keys=True, separators=(",", ":")),
        )


def handoff_pending_approval(state: dict[str, Any], new_token: str) -> None:
    """Keep a successful approval terminal exact across worker cleanup revocation."""
    from tars.execution_policy import Invocation, binding_for_state

    binding = binding_for_state(state)
    published = binding.published_pending if binding else None
    if binding is None or published is None:
        return
    if (
        published.manifests is not binding.pending
        or state.get("_pending_batch") is not published.batch
        or state.get("pending_tool") is not published.tool
        or not _pending_matches(state, binding)
        or json.dumps(published.tool, sort_keys=True, separators=(",", ":")) != published.tool_json
    ):
        clear_approval(state)
        return
    new_plans = []
    for frozen in binding.pending:
        identity = frozen.identity
        identity["turn_token"] = new_token
        new_plans.append(
            Invocation(
                json.dumps(identity, sort_keys=True, separators=(",", ":")),
                frozen.execution_json,
                frozen.readonly,
            )
        )
    binding.pending = tuple(new_plans)
    binding.published_pending = None


@dataclass(frozen=True, eq=False)
class NonexecutedObservation:
    result: dict
    content: str
    call_id: str
    tool: str
    args_json: str
    source: tuple


def nonexecuted_result(
    state: dict[str, Any] | None, call_id: str, tool: str, args: dict, reason: str
) -> dict:
    """Trusted pre-effect admission seam; not a persisted or model-controlled grant."""
    from tars.agentic.tools.tool_execution_status import mark_server_nonexecuted
    from tars.execution_policy import binding_for_state

    result = {"role": "tool", "tool_call_id": call_id, "content": reason}
    binding = binding_for_state(state)
    if binding and binding.policy.configured:
        source = (
            state.get("_current_turn_id"),
            state.get("_current_turn_uid"),
            state.get("_turn_token"),
            binding.policy.revision,
        )
        binding.nonexecuted.append(
            NonexecutedObservation(
                result,
                reason,
                call_id,
                tool,
                json.dumps(args, sort_keys=True, separators=(",", ":")),
                source,
            )
        )
    else:
        mark_server_nonexecuted(state, result)
    return result


def verified_nonexecuted(state: dict[str, Any], call: tuple, result: dict) -> bool:
    from tars.execution_policy import binding_for_state

    binding = binding_for_state(state)
    if (
        binding is None
        or state.get("_session_deleted")
        or (binding.live is not None and not binding.live())
    ):
        return False
    call_id, tool, args = call
    source = (
        state.get("_current_turn_id"),
        state.get("_current_turn_uid"),
        state.get("_turn_token"),
        binding.policy.revision,
    )
    return any(
        record.result is result
        and record.content == result.get("content")
        and record.call_id == call_id
        and result.get("tool_call_id") == call_id
        and record.tool == tool
        and record.source == source
        and record.args_json == json.dumps(args, sort_keys=True, separators=(",", ":"))
        for record in binding.nonexecuted
    )


@dataclass(frozen=True, eq=False)
class ApprovalTransition:
    binding: PolicyBinding
    pending_batch: list
    pending_tool: dict
    manifests: tuple[Invocation, ...]
    owner_id: str
    old_epoch: int
    old_uid: str
    old_token: str
    user_text: str


def capture_approval_transition(
    state: dict[str, Any], *, owner_id: str, user_text: str
) -> ApprovalTransition | None:
    """Called only by owner-checked routes, before applying an approval message."""
    from tars.execution_policy import binding_for_state, invocation
    from tars.server.confirmation import approval_command_kind

    binding = binding_for_state(state)
    if binding is None or not binding.policy.configured:
        return None
    binding.transition = None
    approves_tool = approval_command_kind(user_text) == "tool"
    if (not binding.pending and approves_tool and state.get("user_id") == owner_id
            and binding.scope == "parent"):
        binding.pending = _retry_pending_manifests(state)
    if (
        not approves_tool
        or not binding.pending
        or state.get("user_id") != owner_id
        or binding.scope != "parent"
    ):
        clear_approval(state)
        return None
    batch, tool = state.get("_pending_batch"), state.get("pending_tool")
    if not isinstance(batch, list) or not isinstance(tool, dict):
        return None
    if len(batch) != len(binding.pending):
        return None
    try:
        for item, frozen in zip(batch, binding.pending):
            call_id, name, args = item
            if invocation(state, call_id, name, args, frozen.identity["cwd"]) != frozen:
                return None
    except (ValueError, TypeError, OSError):
        return None
    proof = ApprovalTransition(
        binding,
        batch,
        tool,
        binding.pending,
        owner_id,
        state["_current_turn_id"],
        state["_current_turn_uid"],
        str(state.get("_turn_token") or ""),
        user_text,
    )
    binding.transition = proof
    return proof


def bind_approval_transition(state: dict[str, Any], proof: ApprovalTransition | None) -> bool:
    from tars.execution_policy import binding_for_state, invocation

    """Bind one authenticated approval transition to the new exact worker epoch."""
    binding = binding_for_state(state)
    if proof is None:
        return False
    if (
        binding is None
        or binding is not proof.binding
        or binding.transition is not proof
        or binding.pending is not proof.manifests
        or state.get("_pending_batch") is not proof.pending_batch
        or state.get("pending_tool") is not proof.pending_tool
        or state.get("user_id") != proof.owner_id
        or state.get("_current_turn_id") != proof.old_epoch + 1
        or state.get("_current_turn_uid") == proof.old_uid
        or str(state.get("user_text") or "") != proof.user_text
    ):
        if binding:
            binding.transition = None
        return False
    binding.transition = None
    new_plans = []
    try:
        for item, frozen in zip(proof.pending_batch, proof.manifests):
            call_id, name, args = item
            current = invocation(state, call_id, name, args, frozen.identity["cwd"])
            original, actual = frozen.identity, current.identity
            epoch_keys = {"turn_id", "source_turn_uid", "turn_token"}
            if {key: value for key, value in original.items() if key not in epoch_keys} != {
                key: value for key, value in actual.items() if key not in epoch_keys
            } or current.execution_json != frozen.execution_json:
                return False
            new_plans.append(current)
    except (ValueError, TypeError, OSError):
        return False
    binding.pending = tuple(new_plans)
    return True


def approve_pending(state: dict[str, Any], *, user_text: str) -> bool:
    from tars.execution_policy import _digest, binding_for_state, invocation, policy_for_state

    binding = binding_for_state(state)
    if not policy_for_state(state).configured:
        return True
    if binding is None or not binding.pending or binding.scope != "parent":
        return False
    batch = state.get("_pending_batch")
    if not isinstance(batch, list) or len(batch) != len(binding.pending):
        return False
    approved_plans = []
    for item, frozen in zip(batch, binding.pending):
        try:
            call_id, tool, args = item
            current = invocation(state, call_id, tool, args, frozen.identity["cwd"])
        except (ValueError, TypeError, OSError):
            return False
        original, actual = frozen.identity, current.identity
        original_epoch, actual_epoch = original["turn_id"], actual["turn_id"]
        if actual_epoch != original_epoch:
            if (
                type(original_epoch) is not int
                or actual_epoch != original_epoch + 1
                or str(state.get("user_text") or "") != user_text
            ):
                return False
            actual["turn_id"] = original_epoch
            actual["source_turn_uid"] = original["source_turn_uid"]
        if _digest(actual) != _digest(original) or current.execution_json != frozen.execution_json:
            return False
        approved_plans.append(current)
    binding.approved = {p.identity["call_id"]: p for p in approved_plans}
    binding.pending = ()
    binding.approval_epoch = state.get("_current_turn_id")
    binding.approval_uid = state.get("_current_turn_uid")
    return True


def clear_approval(state: dict[str, Any]) -> None:
    from tars.execution_policy import binding_for_state

    binding = binding_for_state(state)
    if binding:
        binding.approved.clear()
        binding.pending = ()
        binding.transition = None
        binding.published_pending = None
        binding.approval_epoch = None
        binding.approval_uid = None
