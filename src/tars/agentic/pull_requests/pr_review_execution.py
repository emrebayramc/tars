"""Bounded evidence policy for source-focused pull-request reviews.

The review workflow has one authoritative changed-file inventory. It seeds an
explicit candidate ledger, so follow-up file reads cannot drift into repeated
PR metadata fetches or unrelated repository exploration.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from tars.agentic.pull_requests.pr_file_tool import validate_file_request
from tars.agentic.pull_requests.pr_review_cache import cache_review, restore_unchanged_review, same_pr
from tars.agentic.pull_requests.pr_review_evidence import (
    entry_args as _entry_args,
)
from tars.agentic.pull_requests.pr_review_evidence import (
    entry_output as _entry_output,
)
from tars.agentic.pull_requests.pr_review_evidence import (
    glob_paths as _glob_paths,
)
from tars.agentic.pull_requests.pr_review_evidence import (
    grep_paths as _grep_paths,
)
from tars.agentic.pull_requests.pr_review_evidence import (
    paths_from_json as _paths_from_json,
)
from tars.agentic.pull_requests.pr_review_evidence import (
    successful_source_read_output,
    successful_tool_output,
)
from tars.agentic.pull_requests.pr_review_file_evidence import pinned_reads, record_pinned_read
from tars.agentic.pull_requests.pr_review_profile import (
    _enqueue_live_snapshot,
    _profile,
    initialize_pr_review_execution,
    pull_request_target,
)
from tars.agentic.pull_requests.pr_review_support import (
    supporting_profile_for_call,
    supporting_profile_for_result,
    supporting_profiles,
)
from tars.agentic.pull_requests.pr_snapshot_tool import (
    _pull_request_coordinates,
    normalize_pull_request_reference,
)
from tars.agentic.tools.tool_result_artifacts import tool_result_artifact_path

_UNBOUNDED_SOURCE_TOOLS = frozenset(
    {
        "AwaitShell",
        "MCPCallTool",
        "ReadLints",
        "SemanticSearch",
        "Task",
        "WebFetch",
        "WebSearch",
        "explore",
    }
)


def _canonical_path(path: Any, cwd: str) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = Path(cwd) / candidate
    return str(candidate.resolve())


def _is_review_support_path(path: Any, cwd: str) -> bool:
    """Allow repository instructions, but never cached tool-result artifacts."""
    canonical = _canonical_path(path, cwd)
    if not canonical:
        return False
    resolved = Path(canonical)
    guidance = (Path(cwd) / ".tars").resolve()
    skills = guidance / "skills"
    return (
        resolved.name == "AGENTS.md"
        or resolved.parent == guidance and resolved.name in {"rules.md", "context.json"}
        or resolved == skills or skills in resolved.parents
    )


def _snapshot_source(fn_name: str, fn_args: dict[str, Any]) -> str:
    """Identify the sole dedicated live PR evidence tool."""
    if fn_name != "GetPullRequestSnapshot":
        return ""
    reference = str(fn_args.get("pr") or "").strip()
    try:
        normalize_pull_request_reference(reference)
    except ValueError:
        return ""
    return "github_pr_live_head_files"


def _live_snapshot(output: str) -> tuple[str, list[str]] | None:
    """Parse the live head and changed paths from the dedicated PR response."""
    try:
        parsed = json.loads(output)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    head = parsed.get("headRefOid")
    files = parsed.get("files")
    if (
        not isinstance(head, str)
        or not head.strip()
        or not isinstance(files, list)
        or parsed.get("filesComplete") is not True
    ):
        return None
    return head.strip(), _paths_from_json(files)


def _is_snapshot_artifact(profile: dict[str, Any], path: Any, cwd: str) -> bool:
    snapshot = profile.get("snapshot")
    if not isinstance(snapshot, dict):
        return False
    artifacts = [snapshot.get("artifact_path"), snapshot.get("inventory_artifact_path")]
    artifacts.extend(
        read["artifact_path"] for entry in profile.get("candidate_ledger") or []
        if isinstance(entry, dict) and entry.get("revision") == snapshot.get("head_ref_oid")
        for read in pinned_reads(entry)
    )
    return any(
        isinstance(artifact, str) and artifact
        and _canonical_path(artifact, cwd) == _canonical_path(path, cwd)
        for artifact in artifacts
    )


def _ledger_entry(profile: dict[str, Any], canonical_path: str) -> dict[str, Any] | None:
    for entry in profile.get("candidate_ledger") or []:
        if isinstance(entry, dict) and entry.get("canonical_path") == canonical_path:
            return entry
    return None


def _append_candidate(
    profile: dict[str, Any],
    *,
    path: str,
    cwd: str,
    origin: str,
    source_call_id: str,
) -> None:
    canonical_path = _canonical_path(path, cwd)
    if not canonical_path or _ledger_entry(profile, canonical_path):
        return
    profile.setdefault("candidate_ledger", []).append(
        {
            "path": path,
            "canonical_path": canonical_path,
            "origin": origin,
            "source_call_id": source_call_id,
            "status": "unread",
        }
    )


def pr_review_tool_block(
    state: dict[str, Any] | None,
    *,
    tc_id: str,
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
) -> str:
    """Return a deterministic block message when a review call exceeds its ledger."""
    if state is None:
        return ""
    profile = _profile(state)
    if profile is None:
        if not state.get("_review_task"):
            return ""
        if fn_name == "GetPullRequestSnapshot":
            return "" if _snapshot_source(fn_name, fn_args) else (
                "BLOCKED: GetPullRequestSnapshot requires a pull request number or full GitHub "
                "pull request URL."
            )
        if fn_name in {"ReadSkill", "MCPListTools", "AskQuestion", "GetUsageStats"}:
            return ""
        if fn_name in {"Read", "FileOutline"} and _is_review_support_path(
            fn_args.get("path") or fn_args.get("file_path"), cwd,
        ):
            return ""
        return "BLOCKED: collect the authoritative PR snapshot before review source reads."

    try:
        support = supporting_profile_for_call(state, fn_name, fn_args)
    except ValueError as error:
        return f"BLOCKED: {error}"
    if support is None and fn_name in {"Read", "FileOutline"}:
        path = fn_args.get("path") or fn_args.get("file_path") or ""
        support = next((
            source for source in supporting_profiles(state)
            if _is_snapshot_artifact(source, path, cwd)
        ), None)
    if support is not None:
        profile = support
        calls = profile.setdefault("call_ids", [])
        if tc_id not in calls:
            calls.append(tc_id)

    snapshot_source = _snapshot_source(fn_name, fn_args)
    if fn_name == "GetPullRequestSnapshot" and not snapshot_source:
        return (
            "BLOCKED: GetPullRequestSnapshot requires a pull request number or full GitHub "
            "pull request URL."
        )
    if snapshot_source:
        requested_target = pull_request_target(fn_args.get("pr"))
        if (profile.get("pr_target") != requested_target
                or not same_pr(profile["pr_reference"], str(fn_args.get("pr") or ""))):
            return (
                "BLOCKED: GetPullRequestSnapshot target does not match the active PR review "
                "profile; reinitialize review evidence for the requested PR."
            )
        review_push_head = profile.get("review_push_head")
        if review_push_head and (
            fn_args.get("known_head_ref_oid") != review_push_head
            or fn_args.get("known_base_ref_oid") is not None
        ):
            return (
                f"BLOCKED: use known_head_ref_oid={review_push_head} without "
                "known_base_ref_oid to verify the pushed commit and review the full live head."
            )
        snapshot = profile.get("snapshot")
        pending = profile.get("snapshot_pending")
        failed = profile.get("snapshot_failed")
        if isinstance(snapshot, dict):
            return (
                "BLOCKED: live PR head-plus-files snapshot is already available from "
                f"{snapshot.get('call_id')}; use its candidate ledger instead of refetching it."
            )
        if isinstance(failed, dict):
            outcome = "was blocked before execution" if failed.get("not_executed") else "failed"
            return (
                f"BLOCKED: the live PR head-plus-files snapshot {outcome} at "
                f"{failed.get('call_id')}; stop reads for this PR and report that current evidence "
                "could not be retrieved. Do not fall back to cached artifacts."
            )
        if isinstance(pending, dict) and pending.get("call_id") != tc_id:
            return (
                "BLOCKED: live PR head-plus-files snapshot is already pending from "
                f"{pending.get('call_id')}; wait for that authoritative result."
            )
        profile["snapshot_pending"] = {
            "call_id": tc_id,
            "source": snapshot_source,
            "pr_target": requested_target,
        }
        return ""

    snapshot = profile.get("snapshot")
    snapshot_failed = profile.get("snapshot_failed")
    if fn_name == "GetPullRequestReviewHistory":
        if not same_pr(profile["pr_reference"], str(fn_args.get("pr") or "")):
            return "BLOCKED: review history target must match the active PR."
        if not isinstance(snapshot, dict):
            return "BLOCKED: collect the live PR snapshot before related review history."
        return ""
    if isinstance(snapshot_failed, dict) and fn_name not in {
        "AskQuestion", "GetUsageStats", "MCPListTools",
    }:
        return (
            "BLOCKED: live PR head-plus-files retrieval failed; reads for this PR are stopped. "
            "Do not use cached artifacts, prior snapshots, or repository source."
        )
    if fn_name == "GetPullRequestFile":
        try:
            validate_file_request(
                fn_args.get("revision"), fn_args.get("path"),
                fn_args.get("start_line", 1), fn_args.get("end_line"),
            )
        except ValueError as error:
            return f"BLOCKED: {error}"
        if (not isinstance(snapshot, dict)
                or fn_args["revision"] != snapshot["head_ref_oid"]
                or not same_pr(profile["pr_reference"], str(fn_args.get("pr") or ""))):
            return "BLOCKED: read the requested PR file at the admitted snapshot head."
        return ""
    if fn_name in {"Read", "FileOutline"}:
        path = fn_args.get("path") or fn_args.get("file_path") or ""
        if _is_review_support_path(path, cwd) or _is_snapshot_artifact(profile, path, cwd):
            return ""
        if not isinstance(snapshot, dict):
            return (
                "BLOCKED: collect the authoritative PR-file snapshot before follow-up source "
                "reads. Repository instructions and archived tool results remain readable."
            )
        return (
            "BLOCKED: workspace source is not evidence for the reviewed revision. "
            "Use GetPullRequestFile for changed files and unchanged dependencies at "
            f"head {snapshot.get('head_ref_oid')}, or read the pinned snapshot artifact."
        )

    if fn_name == "Grep":
        path = fn_args.get("path") or fn_args.get("file_path") or ""
        if _is_review_support_path(path, cwd):
            return ""

    if fn_name == "Shell":
        return (
            "BLOCKED: arbitrary Shell is disabled during bounded PR review because it can return "
            "unaccounted source. Use the cached snapshot, ledger reads, or bounded Grep/Glob "
            "discovery."
        )

    if fn_name in _UNBOUNDED_SOURCE_TOOLS or fn_name.startswith("browser_"):
        return (
            f"BLOCKED: {fn_name} is disabled during bounded PR review because its source output "
            "cannot be constrained by the candidate ledger. Use GetPullRequestFile for "
            "ledger paths or bounded Grep/Glob discovery."
        )

    if fn_name in {"Grep", "Glob"}:
        if not isinstance(snapshot, dict):
            return "BLOCKED: collect the authoritative PR-file snapshot before candidate discovery."
        discoveries = profile.setdefault("candidate_discovery_call_ids", [])
        if tc_id not in discoveries:
            discoveries.append(tc_id)
    return ""


def record_pr_review_evidence(
    state: dict[str, Any], *, entries: list[dict[str, Any]], cwd: str
) -> None:
    """Cache the one snapshot and update the explicit ledger from completed calls."""
    profile = _profile(state)
    if profile is None:
        if state.get("_review_scope_ended_turn_id") == state.get("_current_turn_id"):
            return
        user_text = str(state.get("_current_user_text") or state.get("user_text") or "")
        reference = ""
        snapshots = [
            entry for entry in entries
            if entry.get("name") == "GetPullRequestSnapshot"
            and _snapshot_source("GetPullRequestSnapshot", _entry_args(entry))
        ] if state.get("_review_task") else []
        targets = {pull_request_target(_entry_args(entry)["pr"]) for entry in snapshots}
        if len(targets) == 1:
            reference = str(_entry_args(snapshots[0])["pr"])
        if reference:
            snapshot_call_id = next((
                str(entry.get("call_id") or "") for entry in entries
                if entry.get("name") == "GetPullRequestSnapshot"
                and _snapshot_source("GetPullRequestSnapshot", _entry_args(entry))
                and pull_request_target(_entry_args(entry).get("pr"))
                == pull_request_target(reference)
            ), "")
            state["_review_task"] = True
            initialize_pr_review_execution(
                state, user_text=user_text,
                snapshot_call_id=snapshot_call_id,
                enqueue_snapshot=False,
                reference=reference,
            )
            profile = _profile(state)
    if profile is None:
        return

    grouped = {id(profile): (profile, [])}
    for entry in entries:
        support = supporting_profile_for_result(profile, entry.get("call_id"))
        target = support if support is not None else profile
        grouped.setdefault(id(target), (target, []))[1].append(entry)
    for target, target_entries in grouped.values():
        _record_profile_evidence(state, target, entries=target_entries, cwd=cwd)
    cache_review(state, _profile(state) or profile)


def _record_profile_evidence(state, profile, *, entries, cwd):
    pending = profile.get("snapshot_pending")
    if isinstance(pending, dict):
        pending_call_id = str(pending.get("call_id") or "")
        snapshot_entry = next(
            (entry for entry in entries if str(entry.get("call_id") or "") == pending_call_id),
            None,
        )
        if snapshot_entry is not None:
            from tars.agentic.pull_requests.pr_review_push import (
                review_push_snapshot_reference,
                verified_review_push_changes,
            )
            from tars.agentic.pull_requests.pr_scope_persistence import persist_pr_work_scope

            publish_snapshot = (
                profile is _profile(state) and state.get("_pending_pr_review_pushes")
                and review_push_snapshot_reference(state, _entry_args(snapshot_entry)) == profile["pr_reference"]
            )
            if publish_snapshot:
                profile = deepcopy(profile)
            output = _entry_output(snapshot_entry)
            profile["snapshot_pending"] = None
            parsed_snapshot = (
                _live_snapshot(output)
                if snapshot_entry.get("execution_status") != "not_executed"
                and successful_tool_output(output) else None
            )
            reused = (
                snapshot_entry.get("execution_status") != "not_executed"
                and restore_unchanged_review(profile, output, pending_call_id)
            )
            if reused:
                pass
            elif parsed_snapshot is None:
                profile["snapshot_failed"] = {
                    "call_id": pending_call_id,
                    "not_executed": snapshot_entry.get("execution_status") == "not_executed",
                }
            else:
                head, paths = parsed_snapshot
                profile["snapshot"] = {
                    "call_id": pending_call_id,
                    "head_ref_oid": head,
                    "file_count": len(paths),
                    "artifact_path": snapshot_entry.get("artifact_path"),
                    "inventory_artifact_path": tool_result_artifact_path(
                        state, cwd, pending_call_id + "-inventory",
                    ),
                    "base_ref_oid": json.loads(output).get("baseRefOid"),
                }
                profile["review_delta"] = json.loads(output).get("reviewDelta")
                for path in paths:
                    _append_candidate(
                        profile,
                        path=path,
                        cwd=cwd,
                        origin="changed_file",
                        source_call_id=pending_call_id,
                    )
            if publish_snapshot:
                changes = (verified_review_push_changes(state, output, pending_call_id)
                           if reused or parsed_snapshot is not None else {})
                persist_pr_work_scope(state, _pr_review_execution=profile, **changes)

    discovery_ids = {str(value) for value in profile.get("candidate_discovery_call_ids") or []}
    for entry in entries:
        if entry.get("execution_status") == "not_executed":
            continue
        call_id = str(entry.get("call_id") or "")
        name = str(entry.get("name") or "")
        output = str(entry.get("output") or "")
        args = _entry_args(entry)
        if name in {"Grep", "Glob"} and call_id in discovery_ids and successful_tool_output(output):
            paths = (
                _grep_paths(output)
                if name == "Grep"
                else _glob_paths(output, args.get("path") or args.get("file_path"))
            )
            for path in paths:
                _append_candidate(
                    profile,
                    path=path,
                    cwd=cwd,
                    origin="candidate_discovery",
                    source_call_id=call_id,
                )
        if name == "GetPullRequestFile":
            try:
                payload = json.loads(_entry_output(entry))
            except ValueError:
                continue
            snapshot = profile.get("snapshot") or {}
            if (not isinstance(payload, dict)
                    or payload.get("revision") != snapshot.get("head_ref_oid")
                    or payload.get("path") != args.get("path")
                    or not same_pr(profile["pr_reference"], str(args.get("pr") or ""))
                    or not isinstance(payload.get("content"), str)):
                continue
            reference = profile["pr_reference"]
            if reference.startswith("https://"):
                owner, repository, _ = _pull_request_coordinates(reference)
                if str(payload.get("repository") or "").casefold() != f"{owner}/{repository}".casefold():
                    continue
            _append_candidate(
                profile, path=args["path"], cwd=cwd, origin="revision_file",
                source_call_id=call_id,
            )
            ledger_entry = _ledger_entry(profile, _canonical_path(args["path"], cwd))
            record_pinned_read(ledger_entry, payload, entry)
        if name in {"Read", "FileOutline"}:
            path = args.get("path") or args.get("file_path")
            ledger_entry = _ledger_entry(profile, _canonical_path(path, cwd))
            if ledger_entry is None:
                continue
            requests = ledger_entry.get("read_requests") or []
            request = next(
                (
                    item
                    for item in requests
                    if isinstance(item, dict) and str(item.get("call_id") or "") == call_id
                ),
                None,
            )
            if successful_source_read_output(output):
                ledger_entry["status"] = "read"
                ledger_entry["read_call_id"] = call_id
            elif request is not None:
                requests.remove(request)


def format_pr_review_execution_packet(state: dict[str, Any]) -> str:
    from tars.agentic.pull_requests.pr_review_packet import format_review_packet

    return format_review_packet(state)


__all__ = [
    "_enqueue_live_snapshot",
    "format_pr_review_execution_packet",
    "initialize_pr_review_execution",
    "pr_review_tool_block",
    "record_pr_review_evidence",
]
