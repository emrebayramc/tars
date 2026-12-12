"""Explicit checkout verification and receipts for PR-fix delivery."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from tars.agentic.evidence.invocation_evidence import _safe_receipt_text
from tars.agentic.pull_requests.pr_snapshot_metadata import pull_request_metadata
from tars.agentic.pull_requests.pr_snapshot_tool import _pull_request_coordinates, normalize_pull_request_reference
from tars.agentic.workspace.checkout_executor import checkout_arguments, run_checkout_command, uses_remote_checkout

_COMMAND_TIMEOUT = 600


class DeliveryError(Exception):
    def __init__(self, stage, message, *, command_result=None):
        super().__init__(message)
        self.stage = stage
        self.command_result = command_result


@dataclass
class DeliveryCheckout:
    root: str
    state: dict | None
    receipts: list[dict] = field(default_factory=list)
    origin: tuple = field(init=False)

    def __post_init__(self):
        self.origin = self._scope()

    def _scope(self):
        state = self.state or {}
        return tuple(state.get(key) for key in (
            "_current_turn_uid", "_current_turn_id", "_turn_token",
        ))

    def ensure_active(self, stage):
        from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated

        if self.state and (
            self._scope() != self.origin or _turn_was_invalidated(self.state, self.origin[2])
        ):
            raise DeliveryError(stage, "Delivery's originating turn is no longer active.")

    def arguments(self, argv, *, read_only=False):
        return checkout_arguments(argv, self.root, timeout=_COMMAND_TIMEOUT, read_only=read_only)

    def run(self, stage, argv, *, read_only=False, call_id=None):
        self.ensure_active(stage)
        try:
            result = run_checkout_command(
                argv, self.root, self.state, timeout=_COMMAND_TIMEOUT, read_only=read_only,
                **({"call_id": call_id} if call_id is not None else {}),
            )
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
            result = {"returncode": -1, "stdout": "", "stderr": str(error)}
        self.receipts.append({
            "stage": stage,
            "argv": ["sh", "-lc", "[redacted validation command]"] if argv[:2] == ["sh", "-lc"]
            else [_safe_receipt_text(arg) for arg in argv],
            "returncode": result["returncode"],
            "stdout": _safe_receipt_text(result["stdout"]),
            "stderr": _safe_receipt_text(result["stderr"]),
            "stdout_chars": len(result["stdout"]), "stderr_chars": len(result["stderr"]),
        })
        if result["returncode"] != 0:
            raise DeliveryError(
                stage, "Command failed; see its execution receipt.", command_result=result,
            )
        self.ensure_active(stage)
        # Verification must use the full protocol output, never a bounded display excerpt.
        return result["stdout"].rstrip("\r\n")

    def target(self, pr, stage="pr_target"):
        owner, repository, number = _pull_request_coordinates(pr)
        output = self.run(stage, ["gh", "api", f"repos/{owner}/{repository}/pulls/{number}"],
                          read_only=True)
        try:
            metadata = pull_request_metadata(json.loads(output))
            target_reference = normalize_pull_request_reference(metadata["url"])
        except (KeyError, TypeError, ValueError) as error:
            raise DeliveryError(stage, f"Invalid PR metadata: {error}") from error
        if target_reference.casefold() != pr.casefold():
            raise DeliveryError(stage, "Resolved PR identity differs from the requested URL.")
        self.receipts[-1]["stdout"] = json.dumps({
            key: metadata[key] for key in (
                "url", "repository", "headRepository", "headRefName", "headRefOid", "state",
            )
        })
        self.receipts[-1]["stdout_projection"] = "PR identity; full JSON was parsed before projection."
        return metadata

    def verify_head(self, branch, head, *, stage="checkout_head"):
        actual_branch = self.run(stage + "_branch", ["git", "branch", "--show-current"], read_only=True)
        actual_head = self.run(stage, ["git", "rev-parse", "HEAD"], read_only=True)
        if actual_branch != branch or actual_head != head:
            raise DeliveryError(stage, "Checkout branch or HEAD differs from the selected PR revision.")

    def verify_changes(self, paths, *, stage="change_boundary"):
        changed = set()
        for label, argv in (
            ("unstaged", ["git", "diff", "--name-only", "--no-renames", "-z"]),
            ("staged", ["git", "diff", "--cached", "--name-only", "--no-renames", "-z"]),
            ("untracked", ["git", "ls-files", "--others", "--exclude-standard", "-z"]),
        ):
            changed.update(filter(None, self.run(stage + "_" + label, argv, read_only=True).split("\0")))
        if not changed or changed.difference(paths):
            raise DeliveryError(stage, "No changes, or changes exist outside intended_paths.")

    def verify_clean(self, stage):
        output = self.run(stage, ["git", "status", "--porcelain", "-z", "--untracked-files=all"],
                          read_only=True)
        if output:
            raise DeliveryError(stage, "Checkout has remaining changes; no clean result is claimed.")


def github_remote_repository(remote):
    """Parse the Git remote protocol, not arbitrary command or output text."""
    if remote.casefold().startswith("git@github.com:"):
        path = remote[len("git@github.com:"):]
    else:
        parsed = urlparse(remote)
        if parsed.scheme not in {"https", "ssh"} or parsed.hostname != "github.com":
            return None
        path = parsed.path.lstrip("/")
    path = path.removesuffix(".git")
    return path.casefold() if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", path) else None


def delivery_inputs(args, cwd, state):
    pr = normalize_pull_request_reference(args.get("pr"))
    if not pr.startswith("https://"):
        raise ValueError("Delivery requires a full PR URL, not a repository-ambiguous number.")
    _pull_request_coordinates(pr)
    prior = historical_checkout(state, cwd)
    path = args.get("repository_path")
    if not path and prior and prior["pr_url"].casefold() == pr.casefold():
        path = prior["repository_path"]
    if not isinstance(path, str) or not PurePosixPath(path).is_absolute():
        raise ValueError("Supply an absolute repository_path or a matching recorded PR checkout.")
    root = path if uses_remote_checkout(state) else str(Path(path).resolve())
    head = args.get("expected_head_oid")
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("expected_head_oid must be the current PR snapshot's full head SHA.")
    paths = args.get("intended_paths")
    if not isinstance(paths, list) or not paths or any(
        not isinstance(path, str) or not path or path.startswith(("/", ":"))
        or path == "." or ".." in PurePosixPath(path).parts or "\\" in path
        or "\0" in path or str(PurePosixPath(path)) != path for path in paths
    ):
        raise ValueError("intended_paths must contain literal repository-relative file paths.")
    return pr, root, head, paths


def historical_checkout(state, cwd):
    record = (state or {}).get("_last_pr_checkout")
    if (not isinstance(record, dict) or record.get("source_workspace") != cwd
            or record.get("session_id") != (state or {}).get("session_id")):
        return None
    return {
        **record,
        "interpretation": (
            "Historical verified checkout, not current HEAD, ownership, or approval. "
            "Reuse its path only for this PR; recheck the selected revision before acting. "
            "The session working directory has not changed."
        ),
    }


def record_checkout(state, cwd, root, target, head, call_id):
    if state is None:
        return
    state["_last_pr_checkout"] = {
        "session_id": state.get("session_id"), "source_workspace": cwd,
        "repository_path": root, "pr_url": target["url"],
        "head_repository": target["headRepository"],
        "branch": target["headRefName"], "checkout_head": head,
        "pr_head": target["headRefOid"], "source_call_id": call_id,
        "source_turn_uid": state.get("_current_turn_uid"),
        "observed_at": datetime.now(UTC).isoformat(),
    }
    checkpoint = state.get("_session_checkpoint")
    if callable(checkpoint):
        checkpoint()
