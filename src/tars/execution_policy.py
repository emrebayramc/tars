"""Opt-in operator execution boundary. Not an operating-system sandbox.

This module is deliberately dependency-light: import and freeze it before workspace
configuration or plugins. Authority and environment values live only in runtime
objects, never in session JSON or broad model-controlled approval flags.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tars.execution_github import GITHUB_ENV_DIGEST, GITHUB_ENV_PROFILE, GITHUB_TOOLS
from tars.execution_readonly import _path, compile_readonly

if TYPE_CHECKING:
    from tars.execution_approval import (
        ApprovalTransition,
        NonexecutedObservation,
        PublishedApproval,
    )

POLICY_ENV = "TARS_EXECUTION_POLICY"
STARTUP_ENV = "TARS_EXECUTION_POLICY_STARTUP"
VERSION = 1
ENV_PROFILE = "tars-minimal-v1"
_ENV = {
    "PATH": "/usr/bin:/bin",
    "LANG": "C",
    "LC_ALL": "C",
    "HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_PAGER": "cat",
    "PAGER": "cat",
}
ENV_DIGEST = hashlib.sha256(
    json.dumps(_ENV, sort_keys=True, separators=(",", ":")).encode()
).hexdigest()


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class ExecutionPolicy:
    configured: bool = False
    security: str = "full"
    ask: str = "off"
    invalid: bool = False

    @property
    def revision(self) -> str:
        return _digest(
            {
                "version": VERSION,
                "configured": self.configured,
                "security": self.security,
                "ask": self.ask,
                "invalid": self.invalid,
            }
        )

    def metadata(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "configured": self.configured,
            "security": self.security,
            "ask": self.ask,
            "revision": self.revision,
            "invalid": self.invalid,
        }


def parse_policy(raw: str | None, *, configured: bool = True) -> ExecutionPolicy:
    if not configured:
        return ExecutionPolicy()
    try:

        def unique(pairs):
            if len({key for key, _ in pairs}) != len(pairs):
                raise ValueError("duplicate keys")
            return dict(pairs)

        if raw is None or chr(92) in raw:
            return ExecutionPolicy(True, "deny", "off", True)
        value = json.loads(raw, object_pairs_hook=unique)
        if (
            not isinstance(value, dict)
            or set(value) != {"security", "ask"}
            or value["security"] not in {"deny", "allowlist", "full"}
            or value["ask"] not in {"off", "on-miss", "always"}
        ):
            return ExecutionPolicy(True, "deny", "off", True)
        return ExecutionPolicy(True, value["security"], value["ask"])
    except (ValueError, TypeError):
        return ExecutionPolicy(True, "deny", "off", True)


def policy_from_environment(env: dict[str, str]) -> ExecutionPolicy:
    if STARTUP_ENV in env:
        try:

            def unique(pairs):
                if len({key for key, _ in pairs}) != len(pairs):
                    raise ValueError("duplicate keys")
                return dict(pairs)

            if chr(92) in env[STARTUP_ENV]:
                raise ValueError("escaped transport keys are not supported")
            envelope = json.loads(env[STARTUP_ENV], object_pairs_hook=unique)
            if (
                isinstance(envelope, dict)
                and set(envelope) == {"configured"}
                and envelope["configured"] is False
            ):
                return ExecutionPolicy()
            if (
                isinstance(envelope, dict)
                and set(envelope) == {"configured", "policy"}
                and envelope["configured"] is True
            ):
                return parse_policy(json.dumps(envelope["policy"]))
        except (ValueError, TypeError):
            pass
        return ExecutionPolicy(True, "deny", "off", True)
    return parse_policy(env.get(POLICY_ENV), configured=POLICY_ENV in env)


# Import-time capture also protects direct server/app factories from plugin imports.
_STARTUP_POLICY = policy_from_environment(dict(os.environ))


def freeze_startup_policy() -> ExecutionPolicy:
    return _STARTUP_POLICY


def startup_environment(env: dict[str, str] | None = None) -> dict[str, str]:
    result = dict(os.environ if env is None else env)
    p = freeze_startup_policy()
    envelope = (
        {"configured": True, "policy": {} if p.invalid else {"security": p.security, "ask": p.ask}}
        if p.configured
        else {"configured": False}
    )
    result[STARTUP_ENV] = json.dumps(envelope, sort_keys=True, separators=(",", ":"))
    result.pop(POLICY_ENV, None)
    return result


@dataclass(frozen=True)
class Invocation:
    identity_json: str
    execution_json: str
    readonly: bool

    @property
    def digest(self) -> str:
        return _digest(
            {
                "identity": json.loads(self.identity_json),
                "execution": json.loads(self.execution_json),
            }
        )

    @property
    def identity(self) -> dict[str, Any]:
        return json.loads(self.identity_json)

    @property
    def execution(self) -> dict[str, Any]:
        return json.loads(self.execution_json)


@dataclass
class PolicyBinding:
    policy: ExecutionPolicy
    state: dict[str, Any]
    scope: str = "parent"
    root: str = ""
    live: Callable[[], bool] | None = None
    manifests: dict[str, Invocation] = field(default_factory=dict)
    revoked_calls: set[str] = field(default_factory=set)
    pending: tuple[Invocation, ...] = ()
    approved: dict[str, Invocation] = field(default_factory=dict)
    approval_epoch: Any = None
    approval_uid: str | None = None
    transition: ApprovalTransition | None = None
    published_pending: PublishedApproval | None = None
    nonexecuted: list[NonexecutedObservation] = field(default_factory=list)
    contexts: dict[str, dict[str, Any]] = field(default_factory=dict)
    context_live: Callable[[], bool] | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)


def _resolved_root(raw: str) -> str:
    normalized = os.path.realpath(raw)
    if os.name == "nt":
        drive, _ = os.path.splitdrive(os.getcwd())
        fs_root = f"{drive}{os.sep}" if drive else os.sep
        if normalized.startswith(fs_root):
            return normalized
        if (
            (len(normalized) >= 3 and normalized[0].isalpha() and normalized[1:3] == ":\\")
            or (normalized.startswith("\\\\") and len(normalized) > 2 and normalized[2] != "\\")
        ):
            return normalized
        raise ValueError("invalid root path")
    if not normalized.startswith(os.sep):
        raise ValueError("invalid root path")
    return normalized


def bind_policy(
    state: dict[str, Any],
    policy: ExecutionPolicy,
    runtime: dict | None = None,
    *,
    live: Callable[[], bool] | None = None,
) -> PolicyBinding:
    existing = binding_for_state(state)
    if existing is not None and existing.policy == policy:
        if live is not None:
            existing.live = live
        return existing
    root = _resolved_root(
        state.get("_turn_working_dir") or state.get("working_dir") or os.getcwd()
    )
    binding = PolicyBinding(policy, state, root=root, live=live)
    state["_execution_policy_provider"] = lambda: binding
    if runtime is not None:
        runtime[id(state)] = binding
    return binding


def binding_for_state(state: dict[str, Any] | None) -> PolicyBinding | None:
    provider = state.get("_execution_policy_provider") if isinstance(state, dict) else None
    value = provider() if callable(provider) else None
    return value if isinstance(value, PolicyBinding) and value.state is state else None


def policy_for_state(state: dict[str, Any] | None) -> ExecutionPolicy:
    binding = binding_for_state(state)
    if binding:
        return binding.policy
    if isinstance(state, dict) and "_execution_policy_provider" in state:
        return ExecutionPolicy(True, "deny", "off", True)
    return freeze_startup_policy()


def inherit_policy(child: dict[str, Any], parent: dict[str, Any] | None, cwd: str) -> None:
    policy = policy_for_state(parent)
    if not policy.configured:
        return
    parent_binding = binding_for_state(parent)
    binding = bind_policy(child, policy)
    binding.scope = "child:" + uuid.uuid4().hex
    binding.root = (parent_binding.root if parent_binding else "") or str(Path(cwd).resolve())
    source_uid = (parent or {}).get("_current_turn_uid")
    epoch = (parent or {}).get("_current_turn_id")
    binding.live = lambda: bool(
        parent_binding
        and (parent_binding.live is None or parent_binding.live())
        and (parent or {}).get("_current_turn_uid") == source_uid
        and (parent or {}).get("_current_turn_id") == epoch
        and policy_for_state(parent) == policy
    )
    for key in ("session_id", "_session_id", "_current_turn_uid", "_current_turn_id"):
        if isinstance(parent, dict) and key in parent:
            child[key] = parent[key]


_READ_TOOLS = {
    "Read",
    "ReadChatAttachment",
    "QueryChatAttachment",
    "ViewImage",
    "GetPullRequestSnapshot",
    "GetPullRequestFile",
    "GetPullRequestReviewHistory",
    "FileOutline",
    "Grep",
    "Glob",
    "ReadSkill",
    "ReadProjectContext",
    "RequestToolPack",
    "SelectPrWork",
    "GetUsageStats",
    "ListObjectiveWork",
    "ListInvocationEvidence",
    "ListSessions",
    "AskQuestion",
}


def _effective_timeout(tool: str, args: dict[str, Any]) -> int:
    classes = {"quick": 30, "normal": 60, "validation": 300, "long": 900}
    baseline = 120 if tool in GITHUB_TOOLS else {"Shell": 300, "ReadLints": 300}.get(tool, 60)
    if "timeout_class" in args:
        if args["timeout_class"] not in classes:
            raise ValueError("invalid timeout class")
        baseline = classes[args["timeout_class"]]
    explicit = args.get("timeout_seconds", baseline)
    if type(explicit) is not int or not 1 <= explicit <= 3600 or not math.isfinite(explicit):
        raise ValueError("invalid timeout")
    return explicit


def invocation(
    state: dict[str, Any] | None, call_id: str, tool: str, args: dict[str, Any], cwd: str
) -> Invocation:
    policy = policy_for_state(state)
    binding = binding_for_state(state)
    if not isinstance(args, dict) or not isinstance(tool, str) or not call_id:
        raise ValueError("invalid invocation")
    args_json = json.dumps(args, sort_keys=True, separators=(",", ":"), allow_nan=False)
    args = json.loads(args_json)
    if any(key in args for key in ("env", "environment", "stdin", "shell", "executable")):
        raise ValueError("model execution profiles are not authority")
    state = state or {}
    if not state.get("_current_turn_uid") or type(state.get("_current_turn_id")) is not int:
        raise ValueError("invocation requires an active source turn")
    root = (
        binding.root
        if binding and binding.root
        else _resolved_root(state.get("_turn_working_dir") or state.get("working_dir") or cwd)
    )
    cwd = _path(cwd, cwd, root)
    if "_execution_cwd" in args and (tool != "CheckoutCommand" or args["_execution_cwd"] != cwd):
        raise ValueError("model execution cwd is not authority")
    if binding and binding.live is not None and not binding.live():
        raise ValueError("session is no longer live")
    if state.get("_session_deleted"):
        raise ValueError("session deleted")
    timeout = _effective_timeout(tool, args)
    execution: dict[str, Any] = {
        "kind": "tool",
        "executable": None,
        "argv": [],
        "timeout_seconds": timeout,
        "env_profile": GITHUB_ENV_PROFILE if tool in GITHUB_TOOLS else ENV_PROFILE,
        "env_digest": GITHUB_ENV_DIGEST if tool in GITHUB_TOOLS else ENV_DIGEST,
    }
    readonly = tool in _READ_TOOLS
    if tool == "Shell":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip() or "\x00" in command:
            raise ValueError("invalid command")
        if "approval_required" in args and type(args["approval_required"]) is not bool:
            raise ValueError("invalid approval decision")
        argv = compile_readonly(command, cwd, root)
        readonly = argv is not None
        execution.update(
            kind="argv" if readonly else "shell",
            executable=argv[0] if argv else "/bin/sh",
            argv=argv if argv else ["/bin/sh", "-c", command],
        )
        if readonly:
            execution["timeout_seconds"] = min(timeout, 30)
    elif tool == "CheckoutCommand":
        argv = args.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(t, str) or not t or "\x00" in t for t in argv)
            or not os.path.isabs(argv[0])
        ):
            raise ValueError("checkout requires a pinned executable")
        execution.update(kind="argv", executable=argv[0], argv=argv)
        readonly = False
    elif readonly:
        for key in ("path", "file_path"):
            if key in args:
                _path(args[key], cwd, root)
        if tool == "Glob" and (
            not isinstance(args.get("pattern"), str) or ".." in args["pattern"].split("/")
        ):
            raise ValueError("invalid glob operand")
    identity = {
        "call_id": str(call_id),
        "tool": tool,
        "args": args,
        "session_id": str(state.get("session_id") or state.get("_session_id") or ""),
        "owner_id": str(state.get("user_id") or ""),
        "source_turn_uid": str(state.get("_current_turn_uid") or ""),
        "turn_id": state.get("_current_turn_id"),
        "turn_token": str(state.get("_turn_token") or ""),
        "scope": binding.scope if binding else "parent",
        "root": root,
        "cwd": cwd,
        "repository_id": str(state.get("_turn_repository_id") or state.get("repository_id") or ""),
        "policy_revision": policy.revision,
    }
    return Invocation(
        json.dumps(identity, sort_keys=True, separators=(",", ":")),
        json.dumps(execution, sort_keys=True, separators=(",", ":")),
        readonly,
    )


def admission(
    state: dict[str, Any] | None,
    call_id: str,
    tool: str,
    args: dict[str, Any],
    cwd: str,
    *,
    publish: bool = False,
) -> tuple[str, Invocation | None]:
    policy = policy_for_state(state)
    if not policy.configured:
        return "legacy", None
    if (
        policy.security == "deny"
        or binding_for_state(state) is None
        or tool in {"ReadLints", "NewPrDelivery", "PrReviewFixDelivery", "CheckoutCommand"}
    ):
        return "deny", None
    from tars.agentic.primary.primary_constraints import primary_planning_call

    if primary_planning_call(state, tool, args):
        binding = binding_for_state(state)
        if state.get("_session_deleted") or (
            binding.live is not None and not binding.live()
        ):
            return "deny", None
        # Conversation planning has no executable invocation to approve.
        return "allow", None
    try:
        plan = invocation(state, call_id, tool, args, cwd)
    except (ValueError, TypeError, OSError, OverflowError):
        return "deny", None
    binding = binding_for_state(state)
    if binding and call_id in binding.revoked_calls:
        return "deny", None
    existing = binding.manifests.get(call_id) if binding else None
    if existing is not None and existing != plan:
        return "deny", None
    approved = binding.approved.get(call_id) if binding else None
    if approved is not None:
        identity = plan.identity
        original = approved.identity
        identity["turn_id"] = original["turn_id"]
        identity["source_turn_uid"] = original["source_turn_uid"]
        if (
            _digest(identity) == _digest(original)
            and plan.execution_json == approved.execution_json
            and binding.approval_epoch == (state or {}).get("_current_turn_id")
            and binding.approval_uid == (state or {}).get("_current_turn_uid")
        ):
            if publish:
                binding.manifests[call_id] = plan
            return "allow", plan
        return "deny", None
    if existing is not None and existing != plan:
        return "deny", None
    requires = (
        policy.ask == "always"
        or (tool == "Shell" and args.get("approval_required") is True)
        or (policy.security == "allowlist" and not plan.readonly)
    )
    decision = "ask" if requires and policy.ask != "off" else "deny" if requires else "allow"
    if decision == "allow" and publish and binding:
        binding.manifests[call_id] = plan
    return decision, plan


def policy_block(
    state: dict[str, Any] | None,
    call_id: str,
    tool: str,
    args: dict[str, Any],
    cwd: str,
    *,
    publish: bool = False,
) -> str | None:
    if (
        tool == "Shell"
        and "approval_required" in args
        and type(args["approval_required"]) is not bool
    ):
        return "BLOCKED: invalid approval decision; no operation executed."
    if (
        not policy_for_state(state).configured
        and tool == "Shell"
        and args.get("approval_required") is True
        and not (isinstance(state, dict) and state.get("_executing_approved_pending_batch"))
    ):
        return "BLOCKED: model-requested approval is required; no operation executed."
    if not (isinstance(state, dict) and state.get("_executing_approved_pending_batch")):
        from tars.agentic.workspace.outside_project import outside_changes

        if outside := outside_changes(state, [(call_id, tool, args)], cwd):
            return (
                f"BLOCKED: this changes files outside the open project ({', '.join(outside)}), which "
                "needs the user's approval. Only the main agent can ask for it; no operation executed."
            )
    if policy_for_state(state).configured and tool in {
        "ReadLints",
        "NewPrDelivery",
        "PrReviewFixDelivery",
        "CheckoutCommand",
    }:
        return (
            "BLOCKED: exact future executable approval is unsupported for this tool "
            "(nonretryable); no operation executed."
        )
    decision, _ = admission(state, call_id, tool, args, cwd, publish=publish)
    if decision in {"legacy", "allow"}:
        return None
    if decision == "ask":
        return (
            "BLOCKED: exact execution-policy approval required (nonretryable); "
            "no operation executed."
        )
    return "BLOCKED: operator execution policy denied this invocation; no operation executed."


def approval_index(
    state: dict[str, Any], batch: list, cwd: str, legacy_finder: Callable[[list], int | None]
) -> int | None:
    if not policy_for_state(state).configured:
        return legacy_finder(batch)
    ask_index = None
    for index, (call_id, tool, args) in enumerate(batch):
        decision, _ = admission(state, call_id, tool, args, cwd)
        if decision == "deny":
            return None
        if decision == "ask" and ask_index is None:
            ask_index = index
    return ask_index


def freeze_pending_approval(state: dict[str, Any], batch: list, cwd: str) -> list:
    snapshot = copy.deepcopy(batch)
    binding = binding_for_state(state)
    if policy_for_state(state).configured:
        if binding is None:
            binding = bind_policy(state, policy_for_state(state))
        binding.pending = tuple(
            invocation(state, call_id, tool, args, cwd) for call_id, tool, args in snapshot
        )
        binding.approved.clear()
    return snapshot


def shell_execution(
    state: dict[str, Any] | None,
    command: str,
    cwd: str,
    timeout: int | float,
    *,
    call_id: str | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    if not policy_for_state(state).configured:
        return None, None
    if os.name == "nt":
        # Plans carry POSIX argv and environment, the contract IDE executors verify.
        return (
            "BLOCKED: operator execution policy runs local Shell only on POSIX "
            "(nonretryable); no operation executed.",
            None,
        )
    binding = binding_for_state(state)
    candidates = [binding.manifests[call_id]] if binding and call_id in binding.manifests else []
    for plan in candidates:
        identity = plan.identity
        if identity["tool"] != "Shell" or identity["args"].get("command") != command:
            continue
        if identity["cwd"] != str(Path(cwd).resolve()):
            continue
        expected = _effective_timeout("Shell", identity["args"])
        if timeout != expected:
            continue
        block = policy_block(state, identity["call_id"], "Shell", identity["args"], cwd)
        if block:
            return block, None
        return None, {**plan.execution, "env": dict(_ENV)}
    # A direct leaf can compile only readonly; never borrow another call's grant.
    decision, plan = admission(
        state,
        call_id or "direct-shell",
        "Shell",
        {"command": command, "timeout_seconds": timeout},
        cwd,
    )
    if decision == "allow" and plan and (plan.readonly or policy_for_state(state).ask != "always"):
        return None, {**plan.execution, "env": dict(_ENV)}
    return (
        "BLOCKED: exact execution-policy approval required (nonretryable); no operation executed.",
        None,
    )
