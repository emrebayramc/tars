"""Retain pinned review evidence; renew freshness with explicit revision receipts."""
from __future__ import annotations

import json
from copy import deepcopy

_CACHE_KEY = "_pr_review_cached_evidence"


def same_pr(left, right):
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    if left.startswith("https://") and right.startswith("https://"):
        return left.rstrip("/") == right.rstrip("/")
    return left.rstrip("/").rsplit("/", 1)[-1] == right.rstrip("/").rsplit("/", 1)[-1]


def prior_review(state, reference):
    cached = state.get(_CACHE_KEY)
    if (not isinstance(cached, dict)
            or cached.get("working_dir") != state.get("working_dir")
            or not same_pr(cached.get("pr_reference"), reference)):
        return None
    snapshot = cached.get("snapshot")
    if (not isinstance(snapshot, dict) or not snapshot.get("head_ref_oid")
            or not snapshot.get("base_ref_oid") or not snapshot.get("artifact_path")):
        return None
    return deepcopy(cached)


def snapshot_arguments(profile):
    args = {"pr": profile["pr_reference"]}
    if head := profile.get("review_push_head"):
        return {**args, "known_head_ref_oid": head}
    prior = profile.get("prior_review")
    if isinstance(prior, dict):
        snapshot = prior["snapshot"]
        args.update(
            known_head_ref_oid=snapshot["head_ref_oid"],
            known_base_ref_oid=snapshot["base_ref_oid"],
        )
    return args


def restore_unchanged_review(profile, output, call_id):
    prior = profile.get("prior_review")
    if not isinstance(prior, dict):
        return False
    try:
        payload = json.loads(output)
    except ValueError:
        return False
    snapshot = prior["snapshot"]
    if (not isinstance(payload, dict) or payload.get("unchanged") is not True
            or payload.get("headRefOid") != snapshot["head_ref_oid"]
            or payload.get("baseRefOid") != snapshot["base_ref_oid"]):
        return False
    profile["snapshot"] = {
        **snapshot, "verified_by_call_id": call_id, "verified_turn_id": profile["turn_id"],
    }
    profile["candidate_ledger"] = prior.get("candidate_ledger") or []
    for entry in profile["candidate_ledger"]:
        entry.pop("read_requests", None)
    profile["snapshot_reused"] = True
    return True


def cache_review(state, profile):
    if not isinstance(profile.get("snapshot"), dict):
        return
    state[_CACHE_KEY] = deepcopy({
        "turn_id": state.get("_current_turn_id"),
        "working_dir": state.get("working_dir"),
        "pr_reference": profile["pr_reference"],
        "snapshot": profile["snapshot"],
        "candidate_ledger": profile.get("candidate_ledger") or [],
    })
