"""Bounded GitHub discussion history for the authenticated user's closed PRs."""
from __future__ import annotations

import json
import re
from collections import Counter

from tars.agentic.pull_requests.pr_snapshot_tool import (
    _pull_request_coordinates,
    _run_gh,
    normalize_pull_request_reference,
)
from tars.execution_github import github_operation


def get_pull_request_review_history(
    pr: str, cwd: str, timeout_seconds: float, limit: int = 8,
    reviewer_login: str | None = None,
    offset: int = 0,
) -> str:
    reference = normalize_pull_request_reference(pr)
    if not reference.startswith("https://"):
        return "ERROR: review history requires a full GitHub pull request URL."
    if type(limit) is not int or not 1 <= limit <= 15:
        return "ERROR: limit must be between 1 and 15."
    if type(offset) is not int or not 0 <= offset < 100:
        return "ERROR: offset must be between 0 and 99."
    if reviewer_login is not None and (
        not isinstance(reviewer_login, str)
        or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", reviewer_login)
    ):
        return "ERROR: reviewer_login must be a GitHub login."
    owner, repository, _ = _pull_request_coordinates(reference)
    listing_limit = 100
    with github_operation(timeout_seconds):
        listing = _run_gh([
            "gh", "pr", "list", "--repo", f"{owner}/{repository}", "--state", "closed",
            "--author", "@me", "--limit", str(listing_limit),
            "--json", "number,title,closedAt,url",
        ], cwd, timeout_seconds)
        if listing.returncode:
            return f"ERROR: closed PR listing failed: {listing.stderr.strip()}"
        pulls = json.loads(listing.stdout)
        if not isinstance(pulls, list):
            return "ERROR: closed PR listing returned invalid data."
        pulls.sort(key=lambda pull: str(pull.get("closedAt") or ""), reverse=True)
        result = []
        limited_routes = []
        window = pulls[offset:offset + limit]
        for pull in window:
            number = pull.get("number")
            if type(number) is not int or number < 1:
                return "ERROR: closed PR listing returned an invalid PR number."
            comments = []
            for route in (
                f"repos/{owner}/{repository}/pulls/{number}/reviews?per_page=100",
                f"repos/{owner}/{repository}/pulls/{number}/comments?per_page=100",
                f"repos/{owner}/{repository}/issues/{number}/comments?per_page=100",
            ):
                response = _run_gh(["gh", "api", route], cwd, timeout_seconds)
                if response.returncode:
                    detail = response.stderr.strip()
                    return f"ERROR: PR #{number} discussion retrieval failed: {detail}"
                entries = json.loads(response.stdout)
                if not isinstance(entries, list):
                    return f"ERROR: PR #{number} discussion returned invalid data."
                if len(entries) == 100:
                    limited_routes.append(route)
                for entry in entries:
                    if not isinstance(entry, dict) or not entry.get("body"):
                        continue
                    comments.append({
                        "author": (entry.get("user") or {}).get("login"),
                        "author_type": (entry.get("user") or {}).get("type"),
                        "body": str(entry["body"])[:700],
                        "url": entry.get("html_url"),
                        "created_at": entry.get("submitted_at") or entry.get("created_at"),
                        "path": entry.get("path"),
                    })
            result.append({
                "number": number, "title": pull.get("title"), "url": pull.get("url"),
                "closed_at": pull.get("closedAt"), "comments": comments,
            })
        all_comments = [comment for pull in result for comment in pull["comments"]]
        commenter_counts = Counter(
            str(comment["author"]) for comment in all_comments if comment["author"]
        )
        candidates = [
            comment for comment in all_comments
            if reviewer_login is None
            or str(comment["author"]).casefold() == reviewer_login.casefold()
        ]
        selected = sorted(
            candidates,
            key=lambda comment: (
                reviewer_login is not None or comment["author_type"] != "Bot",
                str(comment["created_at"] or ""),
            ),
            reverse=True,
        )[:30]
        selected_ids = {id(comment) for comment in selected}
        for pull in result:
            pull["comments"] = [
                comment for comment in pull["comments"] if id(comment) in selected_ids
            ]
        return json.dumps({
            "repository": f"{owner}/{repository}", "pull_requests": result,
            "reviewer_login": reviewer_login, "commenter_counts": commenter_counts,
            "closed_pr_listing_truncated": len(pulls) == listing_limit,
            "closed_prs_considered": len(pulls), "pr_offset": offset,
            "more_closed_prs_available": offset + len(window) < len(pulls),
            "limited_routes": limited_routes, "comments_truncated": len(candidates) > 30,
        })
