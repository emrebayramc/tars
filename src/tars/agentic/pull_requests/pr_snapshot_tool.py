from __future__ import annotations

import base64
import binascii
import json
import re
import subprocess
from urllib.parse import urlparse

from tars.agentic.pull_requests.pr_snapshot_metadata import pull_request_metadata
from tars.execution_github import (
    GITHUB_EXECUTABLE,
    github_environment,
    github_operation,
    github_remaining_seconds,
)

_PR_NUMBER_RE = re.compile(r"^[1-9]\d*$")
_PR_URL_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9]\d*/?$",
    re.IGNORECASE,
)


def normalize_pull_request_reference(value: object) -> str:
    reference = str(value or "").strip()
    if _PR_NUMBER_RE.fullmatch(reference) or _PR_URL_RE.fullmatch(reference):
        return reference.rstrip("/")
    raise ValueError("pr must be a pull request number or full GitHub pull request URL")


def _pull_request_coordinates(url: object) -> tuple[str, str, str]:
    parsed = urlparse(str(url or ""))
    parts = [part for part in parsed.path.split("/") if part]
    if parsed.hostname != "github.com" or len(parts) != 4 or parts[2] != "pull":
        raise ValueError("pull request snapshot returned an invalid GitHub pull request URL")
    owner, repository, number = parts[0], parts[1], parts[3]
    if not _PR_NUMBER_RE.fullmatch(number):
        raise ValueError("pull request snapshot returned an invalid pull request number")
    return owner, repository, number


def _json_pages(output: str) -> list[dict[str, object]]:
    decoder = json.JSONDecoder()
    index = 0
    files: list[dict[str, object]] = []
    while index < len(output):
        while index < len(output) and output[index].isspace():
            index += 1
        if index == len(output):
            break
        page, index = decoder.raw_decode(output, index)
        if not isinstance(page, list) or not all(isinstance(item, dict) for item in page):
            raise ValueError("pull request file page was not a JSON array")
        files.extend(page)
    return files


def _run_gh(
    command: list[str], cwd: str, timeout_seconds: float
) -> subprocess.CompletedProcess[str]:
    from tars.execution_policy import _ENV

    return subprocess.run(
        [GITHUB_EXECUTABLE or "gh", *command[1:]],
        cwd=cwd,
        env=github_environment(_ENV),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=github_remaining_seconds(timeout_seconds),
        check=False,
    )


def _pr_metadata(reference: str, cwd: str, timeout_seconds: float) -> dict[str, object]:
    if reference.isdigit():
        lookup = _run_gh(
            ["gh", "pr", "view", reference, "--json", "url"], cwd, timeout_seconds,
        )
        if lookup.returncode:
            raise ValueError(lookup.stderr.strip() or "PR repository lookup failed")
        reference = json.loads(lookup.stdout)["url"]
    owner, repository, number = _pull_request_coordinates(reference)
    response = _run_gh(
        ["gh", "api", f"repos/{owner}/{repository}/pulls/{number}"], cwd, timeout_seconds,
    )
    if response.returncode:
        raise ValueError(response.stderr.strip() or "PR revision lookup failed")
    return pull_request_metadata(json.loads(response.stdout))


def _pin_omitted_patches(
    files: list[dict[str, object]],
    *,
    owner: str,
    repository: str,
    cwd: str,
    timeout_seconds: float,
) -> str | None:
    """Add immutable blob content whenever GitHub omitted a PR-file patch."""
    for file in files:
        if "patch" in file and file["patch"] is not None:
            continue
        sha = file.get("sha")
        filename = file.get("filename")
        if not isinstance(sha, str) or not sha or not isinstance(filename, str) or not filename:
            return "ERROR: pull request file omitted a patch without a retrievable blob."
        blob = _run_gh(
            ["gh", "api", f"repos/{owner}/{repository}/git/blobs/{sha}"],
            cwd,
            timeout_seconds,
        )
        if blob.returncode != 0:
            detail = (blob.stderr or blob.stdout or "GitHub CLI failed without output.").strip()
            return f"ERROR: pull request blob retrieval failed for {filename}: {detail}"
        try:
            blob_payload = json.loads(blob.stdout)
            if not isinstance(blob_payload, dict) or blob_payload.get("encoding") != "base64":
                return f"ERROR: pull request blob retrieval returned invalid data for {filename}."
            encoded = blob_payload.get("content")
            if not isinstance(encoded, str):
                return f"ERROR: pull request blob retrieval returned invalid data for {filename}."
            content = base64.b64decode(encoded, validate=False)
        except (TypeError, ValueError, binascii.Error):
            return f"ERROR: pull request blob retrieval returned invalid data for {filename}."
        try:
            file["content"] = content.decode("utf-8")
            file["contentEncoding"] = "utf-8"
        except UnicodeDecodeError:
            file["content"] = base64.b64encode(content).decode("ascii")
            file["contentEncoding"] = "base64"
    return None


def get_pull_request_snapshot(
    pr: object, cwd: str, timeout_seconds: float, *,
    known_head_ref_oid: object = None, known_base_ref_oid: object = None,
) -> str:
    with github_operation(timeout_seconds):
        return _get_pull_request_snapshot(
            pr, cwd, timeout_seconds, known_head_ref_oid=known_head_ref_oid,
            known_base_ref_oid=known_base_ref_oid,
        )


def _get_pull_request_snapshot(
    pr: object, cwd: str, timeout_seconds: float, *,
    known_head_ref_oid: object = None, known_base_ref_oid: object = None,
) -> str:
    """Return PR metadata, revision-pinned patches, and the live changed-file inventory."""
    try:
        reference = normalize_pull_request_reference(pr)
    except ValueError as exc:
        return f"ERROR: {exc}"
    try:
        for value in (known_head_ref_oid, known_base_ref_oid):
            if value is not None and (
                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value)
            ):
                raise ValueError("known PR revisions must be full lowercase commit SHAs")
        payload = _pr_metadata(reference, cwd, timeout_seconds)
        if (known_head_ref_oid and known_base_ref_oid
                and payload["headRefOid"] == known_head_ref_oid
                and payload["baseRefOid"] == known_base_ref_oid):
            return json.dumps({**payload, "unchanged": True}, ensure_ascii=False)
        owner, repository, number = _pull_request_coordinates(payload.get("url"))
        pages = _run_gh(
            [
                "gh",
                "api",
                "--paginate",
                f"repos/{owner}/{repository}/pulls/{number}/files?per_page=100",
            ],
            cwd,
            timeout_seconds,
        )
        if pages.returncode != 0:
            detail = (pages.stderr or pages.stdout or "GitHub CLI failed without output.").strip()
            return f"ERROR: pull request file retrieval failed: {detail}"
        files = _json_pages(pages.stdout)
        if len(files) != payload["changedFileCount"]:
            return "ERROR: GitHub did not return the complete changed-file inventory."
        missing_patch = _pin_omitted_patches(
            files,
            owner=owner,
            repository=repository,
            cwd=cwd,
            timeout_seconds=timeout_seconds,
        )
        if missing_patch:
            return missing_patch
        current_payload = _pr_metadata(str(payload["url"]), cwd, timeout_seconds)
        if any(current_payload[field] != payload[field] for field in (
            "url", "repository", "headRepository", "headRefName", "baseRefName",
            "headRefOid", "baseRefOid", "changedFileCount",
        )):
            return (
                "ERROR: pull request changed while its snapshot was being retrieved; "
                "retry the review."
            )
    except FileNotFoundError:
        return "ERROR: GitHub CLI is not installed or is not available on PATH."
    except subprocess.TimeoutExpired:
        return f"TIMEOUT: pull request snapshot did not finish within {timeout_seconds}s."
    except (KeyError, TypeError, ValueError) as exc:
        return f"ERROR: pull request snapshot returned invalid data: {exc}"

    delta = None
    if known_head_ref_oid and payload["headRefOid"] != known_head_ref_oid:
        same_base = current_payload.get("baseRefOid") == known_base_ref_oid
        try:
            comparison = _run_gh(
                ["gh", "api", f"repos/{owner}/{repository}/compare/"
                 f"{known_head_ref_oid}...{payload['headRefOid']}"],
                cwd, timeout_seconds,
            )
            if comparison.returncode:
                delta = {"available": False, "error": comparison.stderr.strip()}
            else:
                compared = json.loads(comparison.stdout)
                if not isinstance(compared, dict):
                    raise ValueError("GitHub comparison did not return an object")
                changed = compared.get("files")
                merge_base = compared.get("merge_base_commit")
                ancestor = merge_base.get("sha") if isinstance(merge_base, dict) else None
                delta = {
                    "available": (
                        same_base and ancestor == known_head_ref_oid
                        and isinstance(changed, list) and len(changed) < 300
                    ),
                    "fromHeadRefOid": known_head_ref_oid,
                    "toHeadRefOid": payload["headRefOid"],
                    "mergeBaseRefOid": ancestor,
                    "files": changed if same_base and isinstance(changed, list) else [],
                }
        except (OSError, subprocess.TimeoutExpired, TypeError, ValueError) as exc:
            delta = {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    return json.dumps(
        {
            **payload,
            "files": files,
            "filesComplete": True,
            **({"reviewDelta": delta} if delta is not None else {}),
        },
        ensure_ascii=False,
        indent=2,
    )


__all__ = ["get_pull_request_snapshot", "normalize_pull_request_reference"]
