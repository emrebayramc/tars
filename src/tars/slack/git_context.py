from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tars.slack.config import SlackClientConfig


@dataclass(frozen=True)
class GitRepoStatus:
    root: Path
    branch: str
    head: str
    remote: str


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    timeout: int = 30,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "git command failed").strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return result


def _install_github_https_auth_env() -> None:
    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        return
    os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")
    # Git for Windows runs this through its bundled sh, which honors the shebang.
    default_dir = tempfile.gettempdir() if os.name == "nt" else "/tmp"
    askpass_path = Path(
        os.environ.get("TARS_GIT_ASKPASS_PATH") or os.path.join(default_dir, "tars-git-askpass.sh")
    )
    askpass_path.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  *Username*) printf '%s\\n' x-access-token ;;\n"
        "  *) printf '%s\\n' \"$GH_TOKEN\" ;;\n"
        "esac\n",
        encoding="utf-8",
        newline="",
    )
    askpass_path.chmod(0o700)
    os.environ["GIT_ASKPASS"] = str(askpass_path)


def _install_ssh_env(config: SlackClientConfig) -> None:
    if not config.git_ssh_key_path:
        return
    parts = [
        "ssh",
        "-i",
        config.git_ssh_key_path,
        "-o",
        "IdentitiesOnly=yes",
    ]
    if config.git_ssh_known_hosts_path:
        parts.extend(["-o", f"UserKnownHostsFile={config.git_ssh_known_hosts_path}"])
    os.environ["GIT_SSH_COMMAND"] = " ".join(parts)


def _clone_args(config: SlackClientConfig, root: Path) -> list[str]:
    args = ["clone"]
    depth = (os.environ.get("TARS_GIT_CLONE_DEPTH") or "1").strip()
    if depth and depth != "0":
        args.extend(["--depth", depth])
    args.extend([config.repo_url, str(root)])
    return args


def ensure_repo(config: SlackClientConfig) -> GitRepoStatus:
    _install_github_https_auth_env()
    _install_ssh_env(config)
    root = config.repo_root.expanduser().resolve()

    if not root.exists():
        if not config.repo_url:
            raise RuntimeError(f"Repo root {root} does not exist and TARS_REPO_URL is not set.")
        root.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", *_clone_args(config, root)],
            cwd=str(root.parent),
            capture_output=True,
            text=True,
            timeout=300,
            check=True,
        )
    elif not (root / ".git").exists():
        if any(root.iterdir()):
            raise RuntimeError(f"Repo root {root} exists but is not a git repository.")
        if not config.repo_url:
            raise RuntimeError(f"Repo root {root} is empty and TARS_REPO_URL is not set.")
        subprocess.run(
            ["git", *_clone_args(config, root)],
            cwd=str(root.parent),
            capture_output=True,
            text=True,
            timeout=300,
            check=True,
        )

    actual_root = Path(
        _run_git(["rev-parse", "--show-toplevel"], cwd=root).stdout.strip()
    ).resolve()
    if actual_root != root:
        raise RuntimeError(
            f"Configured repo root {root} does not match git top-level {actual_root}."
        )

    if config.git_user_name:
        _run_git(["config", "user.name", config.git_user_name], cwd=root)
    if config.git_user_email:
        _run_git(["config", "user.email", config.git_user_email], cwd=root)

    remote = _run_git(["remote", "get-url", "origin"], cwd=root, check=False).stdout.strip()
    if remote:
        _run_git(["fetch", "--dry-run", "origin"], cwd=root, timeout=120)

    return repo_status(root)


def repo_status(root: Path) -> GitRepoStatus:
    root = root.expanduser().resolve()
    actual_root = Path(
        _run_git(["rev-parse", "--show-toplevel"], cwd=root).stdout.strip()
    ).resolve()
    if actual_root != root:
        raise RuntimeError(f"Refusing to run outside configured repo root: {actual_root} != {root}")
    branch = _run_git(["branch", "--show-current"], cwd=root).stdout.strip() or "detached"
    head = _run_git(["rev-parse", "--short", "HEAD"], cwd=root).stdout.strip()
    remote = _run_git(["remote", "get-url", "origin"], cwd=root, check=False).stdout.strip()
    return GitRepoStatus(root=root, branch=branch, head=head, remote=remote)
