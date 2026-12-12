"""Native GitHub reads use a fixed host and only startup credential/network settings."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from contextlib import contextmanager
from contextvars import ContextVar

GITHUB_TOOLS = frozenset({
    "GetPullRequestSnapshot", "GetPullRequestFile", "GetPullRequestReviewHistory",
})
GITHUB_ENV_PROFILE = "tars-github-v1"
GITHUB_ENV_POLICY = {
    "base_profile": "tars-minimal-v1",
    "executable_source": "executor-startup-path",
    "startup_keys": [
        "HOME", "XDG_CONFIG_HOME", "GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN",
        "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
    ],
    "overrides": {"GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1", "GH_PAGER": "cat"},
}
GITHUB_ENV_DIGEST = hashlib.sha256(
    json.dumps(GITHUB_ENV_POLICY, sort_keys=True, separators=(",", ":")).encode()
).hexdigest()
_STARTUP_ENV = {
    key: os.environ[key] for key in GITHUB_ENV_POLICY["startup_keys"] if key in os.environ
}
GITHUB_EXECUTABLE = shutil.which("gh")
_DEADLINE = ContextVar("github_operation_deadline", default=None)


def github_environment(base):
    return {**base, **_STARTUP_ENV, **GITHUB_ENV_POLICY["overrides"]}


@contextmanager
def github_operation(timeout_seconds):
    token = _DEADLINE.set(time.monotonic() + timeout_seconds)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def github_remaining_seconds(timeout_seconds):
    deadline = _DEADLINE.get()
    if deadline is None:
        return timeout_seconds
    remaining = min(timeout_seconds, deadline - time.monotonic())
    if remaining <= 0:
        import subprocess

        raise subprocess.TimeoutExpired("gh", timeout_seconds)
    return remaining
