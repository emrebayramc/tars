"""Exact argv plans and acceptance checks for supported local PR delivery."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

PR_FIELDS = "url,state,headRefOid,headRefName,baseRefName,isCrossRepository,body"
SHA = re.compile(r"[0-9a-f]{40,64}")


def validate_arguments(args, cwd):
    allowed = {
        "delivery_node_id",
        "expected_revision",
        "repository_path",
        "validation_command",
        "commit_message",
        "head_ref",
        "base_ref",
        "title",
        "body",
        "intended_paths",
    }
    if set(args) - allowed:
        raise ValueError("unsupported delivery arguments")
    for key in allowed - {"repository_path", "expected_revision", "intended_paths"}:
        if not isinstance(args.get(key), str) or not args[key].strip():
            raise ValueError(f"missing delivery argument: {key}")
    if type(args.get("expected_revision")) is not int or args["expected_revision"] < 0:
        raise ValueError("explicit integer revision required")
    if args["head_ref"] == args["base_ref"] or any(
        args[key].startswith("-") for key in ("head_ref", "base_ref")
    ):
        raise ValueError("invalid head/base refs")
    if "\\n" in args["body"] or "\n" not in args["body"]:
        raise ValueError("PR body requires real Markdown newlines")
    paths = args.get("intended_paths")
    if (
        not isinstance(paths, list)
        or not paths
        or any(
            not isinstance(p, str)
            or not p
            or p.startswith(("/", ":"))
            or "\\" in p
            or ".." in PurePosixPath(p).parts
            or str(PurePosixPath(p)) != p
            for p in paths
        )
    ):
        raise ValueError("repository-relative intended paths required")
    root = args.get("repository_path", cwd)
    if not isinstance(root, str) or not root.strip():
        raise ValueError("checkout path required")
    return {**args, "repository_path": str(Path(root).resolve())}


def commands(delivery, head=None, url=None):
    a = delivery.origin.arguments
    plan = {
        "ref_head": ["git", "check-ref-format", "--branch", a["head_ref"]],
        "ref_base": ["git", "check-ref-format", "--branch", a["base_ref"]],
        "workspace": ["git", "rev-parse", "--show-toplevel"],
        "repository": ["gh", "repo", "view", "--json", "nameWithOwner,url,defaultBranchRef"],
        "origin": ["git", "remote", "get-url", "origin"],
        "initial_head": ["git", "rev-parse", "HEAD"],
        "checkout_branch": ["git", "branch", "--show-current"],
        "unstaged": ["git", "diff", "--name-only", "-z"],
        "staged": ["git", "diff", "--cached", "--name-only", "-z"],
        "untracked": ["git", "ls-files", "--others", "--exclude-standard", "-z"],
        "validation": ["sh", "-lc", a["validation_command"]],
        "diff_check": ["git", "diff", "--check"],
        "staged_diff_check": ["git", "diff", "--cached", "--check"],
        "post_validation_status": ["git", "status", "--porcelain", "-z", "--untracked-files=all"],
        "stage": ["git", "add", "--", *[f":(literal){p}" for p in a["intended_paths"]]],
        "commit": ["git", "commit", "-m", a["commit_message"]],
        "local_head": ["git", "rev-parse", "HEAD"],
        "push": ["git", "push", "--set-upstream", "origin", f"HEAD:refs/heads/{a['head_ref']}"],
        "remote_head": ["git", "ls-remote", "--exit-code", "origin", f"refs/heads/{a['head_ref']}"],
        "pr_create": [
            "gh",
            "pr",
            "create",
            "--base",
            a["base_ref"],
            "--head",
            a["head_ref"],
            "--title",
            a["title"],
            "--body",
            delivery.body,
        ],
        "final_head": ["git", "rev-parse", "HEAD"],
        "working_tree": ["git", "status", "--short", "--untracked-files=all"],
    }
    if head is not None:
        plan["commit_paths"] = [
            "git",
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            "-z",
            head,
        ]
    if url is not None:
        plan["pr_head"] = ["gh", "pr", "view", url, "--json", PR_FIELDS]
    return plan


def check(condition, message):
    if not condition:
        raise ObjectiveRuntimeError("delivery_unknown", message)


def check_preflight(delivery, outputs, after_validation=False):
    a = delivery.origin.arguments
    repo = json.loads(outputs["repository"])
    url = repo.get("url", "")
    check(
        isinstance(repo.get("nameWithOwner"), str) and url.startswith("https://"),
        "repository identity missing",
    )
    check(url.rstrip("/").endswith("/" + repo["nameWithOwner"]), "repository identity mismatch")
    origin = outputs["origin"]
    normalized = origin.removesuffix(".git").rstrip("/")
    ssh = "git@" + url.removeprefix("https://").replace("/", ":", 1)
    check(normalized in {url.rstrip("/"), ssh}, "push origin differs from PR repository")
    check(outputs["workspace"] == delivery.repository_path, "checkout must be repository root")
    check(
        repo.get("defaultBranchRef", {}).get("name") not in {None, a["head_ref"]},
        "default branch not established or used as head",
    )
    check(outputs["checkout_branch"] == a["head_ref"], "checkout branch mismatch")
    check(bool(SHA.fullmatch(outputs["initial_head"])), "initial SHA invalid")
    changed = {
        p for key in ("unstaged", "staged", "untracked") for p in outputs[key].split("\0") if p
    }
    check(
        bool(changed) and changed <= set(a["intended_paths"]),
        "unrelated or absent intended changes",
    )
    if after_validation:
        entries = [e for e in outputs["post_validation_status"].split("\0") if e]
        check(
            bool(entries)
            and all(
                len(e) >= 4 and not set(e[:2]) & set("RCU") and e[3:] in a["intended_paths"]
                for e in entries
            ),
            "validation changed scope or introduced renames/conflicts",
        )
    return repo


def verify_outputs(delivery, outputs):
    repo = check_preflight(delivery, outputs, after_validation=True)
    a = delivery.origin.arguments
    head, url = outputs["local_head"], outputs["pr_create"]
    check(
        bool(SHA.fullmatch(head)) and head != outputs["initial_head"],
        "delivered SHA invalid or unchanged",
    )
    check(
        bool(re.fullmatch(re.escape(repo["url"].rstrip("/")) + r"/pull/[1-9]\d*", url)),
        "canonical PR identity mismatch",
    )
    check(
        outputs["remote_head"].split() == [head, f"refs/heads/{a['head_ref']}"],
        "remote branch SHA mismatch",
    )
    pr = json.loads(outputs["pr_head"])
    check(
        pr.get("url") == url
        and pr.get("state") == "OPEN"
        and pr.get("headRefOid") == head
        and pr.get("headRefName") == a["head_ref"]
        and pr.get("baseRefName") == a["base_ref"]
        and pr.get("isCrossRepository") is False
        and isinstance(pr.get("body"), str)
        and pr["body"].rstrip("\r\n") == delivery.body.rstrip("\r\n"),
        "PR identity or published body mismatch",
    )
    check(
        outputs["final_head"] == head and not outputs["working_tree"],
        "checkout not verified clean at delivered SHA",
    )
    committed = {p for p in outputs["commit_paths"].split("\0") if p}
    check(
        bool(committed) and committed <= set(a["intended_paths"]),
        "commit paths outside intended scope",
    )
    expected = commands(delivery, head, url)
    check(set(delivery.stages) == set(expected), "stage inventory mismatch")
    check(
        all(stage.argv == expected[name] for name, stage in delivery.stages.items()),
        "receipt command identity mismatch",
    )
    return {
        "commit_sha": head,
        "pr_url": url,
        "repository": repo["nameWithOwner"],
        "head_ref": a["head_ref"],
        "base_ref": a["base_ref"],
        "working_tree_clean": True,
    }
