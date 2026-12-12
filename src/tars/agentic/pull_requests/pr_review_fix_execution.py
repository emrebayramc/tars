"""Deliver a known review fix from its explicit, revision-verified checkout."""

from __future__ import annotations

import json
import re

from tars.agentic.pull_requests.delivery_boundary import record_verified_delivery_stage
from tars.agentic.pull_requests.pr_delivery_checkout import (
    DeliveryCheckout,
    DeliveryError,
    delivery_inputs,
    github_remote_repository,
    record_checkout,
)
from tars.agentic.pull_requests.pr_review_push import (
    acknowledge_review_push,
    pending_review_push,
    record_unapplied_review_push,
    review_push_was_rejected,
    stage_review_push,
    unapplied_review_push,
)
from tars.agentic.pull_requests.pr_work_scope import canonical_pr, selected_pr_work
from tars.agentic.workspace.checkout_executor import new_checkout_call_id


def prior_review_finding(state):
    transition = (state or {}).get("_conversation_transition")
    if not isinstance(transition, dict):
        return ""
    primary = str(transition.get("primary_claim") or "").strip()
    if primary:
        return primary
    return next((str(claim).strip() for claim in transition.get("secondary_claims") or []
                 if claim and str(claim).strip()), "")


def _verify_target(target, branch, head, head_repository=None):
    repository = target.get("headRepository")
    if (target["state"] != "OPEN" or target["headRefName"] != branch
            or target["headRefOid"] != head or not isinstance(repository, dict)
            or not isinstance(repository.get("nameWithOwner"), str)
            or head_repository is not None and repository != head_repository):
        raise DeliveryError("pr_target", "PR is not open at the selected branch, repository, and revision.")


def execute_pr_review_fix_delivery(args, cwd, state=None, call_id=""):
    finding = str(args.get("finding") or prior_review_finding(state)).strip()
    message = str(args.get("commit_message") or "").strip()
    branch = str(args.get("head_ref") or "").strip()
    validation = args.get("validation_command")
    run_hooks = args.get("run_git_hooks")
    if not all((finding, message, branch)) or type(run_hooks) is not bool or validation is not None and (
        not isinstance(validation, str) or not validation.strip()
    ):
        return (
            "ERROR: Supply finding, commit_message, head_ref, explicit run_git_hooks, "
            "and an optional authorized validation_command."
        )
    try:
        pr, root, expected_head, paths = delivery_inputs(args, cwd, state)
    except (TypeError, ValueError) as error:
        return f"ERROR: {error}"
    selected = selected_pr_work(state)
    reference = canonical_pr(pr, state or {})
    pending = pending_review_push(state, reference)
    if selected is None:
        denial = ("pr_selection_missing", "No current PR selection was found. Select this PR for fixes.")
    elif selected.get("kind") != "fix":
        denial = ("pr_fix_not_selected", "This PR selection does not authorize fixes.")
    elif selected.get("reference") != reference:
        denial = ("pr_target_mismatch", "The delivery target differs from the selected PR.")
    elif pending is not None and not pending["acknowledged"]:
        denial = ("pr_push_unresolved", "Get a live snapshot to reconcile the prior push before delivering.")
    elif pending is not None or selected.get("review_active") or (state or {}).get("_review_task"):
        denial = ("pr_review_active", "End the read-only review phase before delivering the fix.")
    else:
        denial = None
    if denial is not None:
        code, message = denial
        return "ERROR: " + json.dumps({
            "type": "tars.pr_delivery_denial.v1", "error_code": code, "error": message,
        })
    checkout = DeliveryCheckout(root, state)
    result = {
        "finding": finding, "status": "failed", "repository_path": root,
        "validation": "requested" if validation else "not_run",
        "git_hooks": "enabled" if run_hooks else "disabled_for_this_delivery",
        "validation_evidence": "Only this invocation's execution is reported; prior checks are not inferred.",
        "receipts": checkout.receipts,
    }
    intent = None
    try:
        checkout.run("head_ref_format", ["git", "check-ref-format", "--branch", branch], read_only=True)
        top = checkout.run("workspace_preflight", ["git", "rev-parse", "--show-toplevel"], read_only=True)
        if top != root:
            raise DeliveryError("workspace_preflight", "repository_path must identify the checkout root.")
        target = checkout.target(pr)
        _verify_target(target, branch, expected_head)
        local_head = checkout.run("local_head", ["git", "rev-parse", "HEAD"], read_only=True)
        resumable = unapplied_review_push(state, reference)
        resuming = local_head != expected_head and resumable is not None and (
            resumable["head"] == local_head and resumable["prior_head"] == expected_head
            and resumable["head_ref"] == branch and resumable["head_repository"] == target["headRepository"]
            and resumable.get("repository_path") == root
        )
        checkout.verify_head(branch, local_head if resuming else expected_head)
        remotes = checkout.run("push_remote", ["git", "remote", "get-url", "--push", "--all", "origin"],
                               read_only=True).splitlines()
        if (len(remotes) != 1
                or github_remote_repository(remotes[0])
                != target["headRepository"]["nameWithOwner"].casefold()):
            raise DeliveryError("push_remote", "Origin must resolve to exactly the PR head repository.")
        if resuming:
            checkout.verify_clean("resume_working_tree")
        else:
            checkout.verify_changes(paths)
        checkout.ensure_active("record_checkout")
        record_checkout(state, cwd, root, target, local_head, call_id)
        if validation:
            checkout.run("validation", ["sh", "-lc", validation])
            result["validation"] = "succeeded"
            checkout.verify_head(branch, local_head, stage="post_validation_head")
            if resuming:
                checkout.verify_clean("post_validation_working_tree")
            else:
                checkout.verify_changes(paths, stage="post_validation_boundary")
        git = ["git"] if run_hooks else ["git", "-c", "core.hooksPath=/dev/null"]
        if not resuming:
            # Pin the head again before staging; never commit a different checkout.
            checkout.verify_head(branch, expected_head, stage="pre_commit_head")
            checkout.run("stage", ["git", "add", "--", *[f":(literal){path}" for path in paths]])
            checkout.run("commit", [*git, "commit", "-m", message])
            local_head = checkout.run("local_head", ["git", "rev-parse", "HEAD"], read_only=True)
        else:
            result["resumed_commit"] = local_head
        if not re.fullmatch(r"[0-9a-f]{40}", local_head):
            raise DeliveryError("local_head", "Commit did not return a full Git SHA.")
        result["local_head"] = local_head
        checkout.verify_head(branch, local_head, stage="pre_push_head")
        checkout.verify_clean("pre_push_working_tree")
        parent = checkout.run("commit_parent", ["git", "rev-parse", f"{local_head}^"], read_only=True)
        changed = checkout.run(
            "committed_paths", ["git", "diff", "--name-only", "--no-renames", "-z", expected_head, local_head],
            read_only=True,
        )
        committed_paths = set(filter(None, changed.split("\0")))
        if parent != expected_head or not committed_paths or committed_paths.difference(paths):
            raise DeliveryError("commit_boundary", "Committed ancestry or paths differ from the approved fix.")
        current = checkout.target(pr, "pre_push_pr")
        _verify_target(current, branch, expected_head, target["headRepository"])
        if selected_pr_work(state) is not selected:
            raise DeliveryError("pre_push_pr", "The selected PR scope changed before push.")
        from tars.agentic.objective.objective_result_fence import argument_digest

        push_argv = [*git, "push", "--porcelain", "--", remotes[0], f"{local_head}:refs/heads/{branch}"]
        push_call_id = new_checkout_call_id() if selected.get("review_cycle") or resuming else None
        with stage_review_push(
            state, selected, head=local_head, prior_head=expected_head, target=current,
            call_id=call_id, checkout_call_id=push_call_id,
            arguments_digest=argument_digest(checkout.arguments(push_argv)),
            repository_path=root,
        ) as intent:
            # Push the verified commit to the verified URL, not mutable HEAD/origin aliases.
            checkout.run("push", push_argv, call_id=push_call_id)
        if state is not None:
            record_verified_delivery_stage(state, phase="push", call_id=call_id,
                                           label="PrReviewFixDelivery")
        if intent is not None:
            acknowledge_review_push(state, reference, intent)
        published = checkout.target(pr, "pr_head")
        _verify_target(published, branch, local_head, target["headRepository"])
        checkout.verify_head(branch, local_head, stage="final_head")
        checkout.verify_clean("working_tree")
        checkout.ensure_active("record_checkout")
        record_checkout(state, cwd, root, published, local_head, call_id)
        if intent is not None:
            result["next_phase"] = "review"
        result.update(status="succeeded", pr_head=local_head, pr_url=pr, working_tree_clean=True)
    except DeliveryError as error:
        result.update(failed_stage=error.stage, error=str(error))
        if (intent is not None and error.stage == "push"
                and review_push_was_rejected(intent, error.command_result)):
            record_unapplied_review_push(state, reference, intent)
            result["push_outcome"] = "rejected"
        if error.stage == "validation":
            result["validation"] = "failed"
    resumable = unapplied_review_push(state, reference)
    if resumable is not None and resumable["head"] == result.get("local_head"):
        result["resumable_head"] = resumable["head"]
    attempted = {receipt["stage"] for receipt in checkout.receipts}
    result["lifecycle_attempts"] = {
        stage: stage in attempted for stage in ("validation", "commit", "push")
    }
    return json.dumps(result, ensure_ascii=False)


__all__ = ["execute_pr_review_fix_delivery", "prior_review_finding"]
