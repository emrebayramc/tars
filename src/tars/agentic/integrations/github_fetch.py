"""GitHub-aware URL rewriting + auth headers for `fetch_url`.

Why this module exists:
The default `urllib`-based `fetch_url` was returning GitHub's login HTML for
every private-repo PR URL because it sent no `Authorization` header and no
`Accept: application/vnd.github.v3.diff`. The agent then assumed "URL fetch
failed" and reviewed the local checkout instead — exactly what the system
prompt forbids. Centralizing the GitHub URL → REST diff translation + auth
header here keeps `fetch_url` deterministic for any github.com URL.

Failure mode is explicit and loud: if the target is a private GitHub URL and
`GH_TOKEN` is not set in the environment, the HTTP call fails with 401/404 —
we do NOT silently degrade to an unauthenticated fetch.
"""

from __future__ import annotations

import os
import re
from urllib.parse import urlparse

_PR_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<num>\d+)/?(?:\?.*)?$"
)

_GITHUB_HOSTS = frozenset({
    "github.com",
    "www.github.com",
    "api.github.com",
    "raw.githubusercontent.com",
})


def is_github_host(url: str) -> bool:
    return urlparse(url).hostname in _GITHUB_HOSTS


def pull_request_diff_url(url: str) -> str | None:
    """Translate a github.com PR URL to its REST API endpoint.

    The REST endpoint, combined with `Accept: application/vnd.github.v3.diff`,
    returns the unified diff as plain text. Returns None for non-PR URLs.
    """
    m = _PR_URL_RE.match(url)
    if m is None:
        return None
    return f"https://api.github.com/repos/{m['owner']}/{m['repo']}/pulls/{m['num']}"


def github_request(url: str) -> tuple[str, dict[str, str]]:
    """Build (final_url, headers) for a fetch.

    - Non-GitHub URL: pass through with just User-Agent.
    - GitHub PR URL: swap to REST API + diff accept type.
    - Other GitHub URL: keep URL, ask for JSON.
    - `GH_TOKEN` set and the URL is https: attach `Authorization: Bearer <token>`
      so private repos and rate-limited public requests work.
    """
    headers: dict[str, str] = {"User-Agent": "TARS/1.0"}
    if not is_github_host(url):
        return url, headers

    pr_api = pull_request_diff_url(url)
    if pr_api is not None:
        final_url = pr_api
        headers["Accept"] = "application/vnd.github.v3.diff"
    else:
        final_url = url
        headers["Accept"] = "application/vnd.github+json"

    token = os.environ.get("GH_TOKEN")
    if token and urlparse(final_url).scheme == "https":
        headers["Authorization"] = f"Bearer {token}"
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    return final_url, headers
