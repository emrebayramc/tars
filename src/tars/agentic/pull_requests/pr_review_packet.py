"""Render destination and supporting PR evidence without changing review scope."""
from __future__ import annotations

from tars.agentic.pull_requests.pr_review_evidence import paths_from_json
from tars.agentic.pull_requests.pr_review_file_evidence import pinned_reads
from tars.agentic.pull_requests.pr_review_profile import _profile
from tars.agentic.pull_requests.pr_review_support import supporting_profiles


def format_review_packet(state):
    profile = _profile(state)
    if profile is None:
        return ""
    sections = [_format_profile(profile, state)]
    for source in supporting_profiles(state):
        sections.append(
            f"[SUPPORTING PR: {source['pr_reference']} - read-only evidence, not a review target]\n"
            + _format_profile(source, state)
        )
    return "\n".join(sections)


def _format_profile(profile, state):
    snapshot = profile.get("snapshot")
    failed = profile.get("snapshot_failed")
    if isinstance(failed, dict):
        outcome = ("was blocked before execution" if failed.get("not_executed")
                   else "failed during retrieval")
        return (
            "[PR REVIEW EXECUTION PROFILE]\n"
            f"- live PR head-plus-files snapshot {outcome} at "
            f"{failed.get('call_id')}; stop reads for this PR and report the actual tool outcome. "
            "Do not attribute it to the environment or GitHub unless the tool output proves that, "
            "and do not use cached artifacts or prior snapshots."
        )
    if not isinstance(snapshot, dict):
        if not profile.get("snapshot_pending"):
            from tars.remote_execution_capabilities import remote_tool_unavailable

            unavailable = remote_tool_unavailable(state, "GetPullRequestSnapshot")
            if unavailable:
                return (
                    "[PR REVIEW EXECUTION PROFILE]\n"
                    f"- live PR head-plus-files snapshot unavailable before dispatch: {unavailable}"
                )
            if head := profile.get("review_push_head"):
                return (
                    "[PR REVIEW EXECUTION PROFILE]\n"
                    f"- call GetPullRequestSnapshot with pr={profile['pr_reference']} and "
                    f"known_head_ref_oid={head}; omit known_base_ref_oid. Review the live head "
                    "and verify it still includes the recorded push."
                )
            prior = profile.get("prior_review")
            if isinstance(prior, dict):
                saved = prior["snapshot"]
                return (
                    "[PR REVIEW EXECUTION PROFILE]\n"
                    f"- cached evidence at {saved['head_ref_oid']} is not yet current; "
                    f"call GetPullRequestSnapshot with pr={profile['pr_reference']}, "
                    f"known_head_ref_oid={saved['head_ref_oid']}, "
                    f"known_base_ref_oid={saved['base_ref_oid']}. Reuse the pinned evidence "
                    "only after an unchanged receipt; changed revisions require new evidence."
                )
            return (
                "[PR REVIEW EXECUTION PROFILE]\n"
                f"- fetch the live PR head and changed-file snapshot for "
                f"{profile.get('pr_reference')} with GetPullRequestSnapshot before review"
            )
        return (
            "[PR REVIEW EXECUTION PROFILE]\n"
            "- TARS is retrieving the live PR head and changed-file snapshot before review; "
            "do not read source or search callers before it completes"
        )

    ledger = [entry for entry in profile.get("candidate_ledger") or [] if isinstance(entry, dict)]
    lines = [
        "[PR REVIEW EXECUTION PROFILE - bounded evidence]",
        (
            "- live PR head-plus-files snapshot: "
            f"{snapshot.get('call_id')} at {snapshot.get('head_ref_oid')} "
            f"({snapshot.get('file_count', len(ledger))} file(s), complete inventory and "
            "revision-pinned patches); do not refetch"
        ),
        (
            "- candidate ledger: "
            f"{len(ledger)} path(s), "
            f"{len(profile.get('candidate_discovery_call_ids') or [])} discovery searches used"
        ),
        "- use GetPullRequestFile at this head for all source, including unchanged dependencies; "
        "workspace search is discovery only, never proof about the reviewed revision",
        "- the snapshot artifact and successful pinned file reads remain reusable while head and "
        "base are unchanged; resolve prior findings and review new risks, without repeating "
        "unchanged source reads",
    ]
    delta = profile.get("review_delta")
    if snapshot.get("artifact_path"):
        lines.append(f"- pinned snapshot: `{snapshot['artifact_path']}`")
    if isinstance(delta, dict) and delta.get("available") is True:
        paths = paths_from_json(delta.get("files") or [])
        lines.append(
            "- changes since the previous reviewed head: " + ", ".join(paths)
            + "; resolve prior findings and inspect these changes at the new head"
        )
    for entry in ledger[:16]:
        lines.append(f"  - `{entry.get('path')}` ({entry.get('origin')}; {entry.get('status')})")
    if len(ledger) > 16:
        lines.append(f"  - ... {len(ledger) - 16} additional ledger entries")
    for entry in ledger:
        if entry.get("revision") == snapshot.get("head_ref_oid"):
            for read in pinned_reads(entry):
                lines.append(
                    f"- pinned `{entry['path']}` lines {read.get('start_line', '?')}-"
                    f"{read.get('end_line', '?')}: `{read['artifact_path']}`"
                )
    return "\n".join(lines)
