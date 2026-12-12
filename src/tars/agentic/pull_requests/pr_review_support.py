"""Keep authorized supporting PR evidence separate from the reviewed destination."""
from __future__ import annotations

from tars.agentic.pull_requests.pr_review_profile import _profile, new_evidence_profile
from tars.agentic.pull_requests.pr_work_scope import PR_READ_TOOLS, canonical_pr, selected_pr_work


def _support_scope(state):
    selection = selected_pr_work(state)
    profile = _profile(state)
    if (selection is None or not selection.get("review_active") or profile is None
            or profile.get("turn_id") != state.get("_current_turn_id")
            or canonical_pr(profile["pr_reference"], state) != selection["reference"]):
        return None, ()
    return profile, selection.get("read_only_prs", [])


def supporting_profiles(state):
    profile, references = _support_scope(state)
    if profile is None:
        return []
    stored = profile.get("supporting_prs", {})
    return [stored[reference] for reference in references if reference in stored]


def supporting_profile_for_call(state, name, args):
    if name not in PR_READ_TOOLS:
        return None
    profile, references = _support_scope(state)
    if profile is None or not references:
        return None
    reference = canonical_pr(args.get("pr"), state)
    if reference not in references:
        return None
    stored = profile.setdefault("supporting_prs", {})
    if reference not in stored:
        stored[reference] = new_evidence_profile(state.get("_current_turn_id"), reference)
    return stored[reference]


def supporting_profile_for_result(profile, call_id):
    # Receipt ownership survives revocation; it does not renew permission to read.
    return next((
        source for source in profile.get("supporting_prs", {}).values()
        if call_id in source.get("call_ids", [])
    ), None)
