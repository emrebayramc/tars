"""Shared launcher startup for local SearXNG; stdout contains shell exports only."""
from __future__ import annotations

import argparse
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit


def configuration(env: dict[str, str]) -> tuple[str, str, bool] | None:
    if env.get("TARS_WEB_SEARCH_PROVIDER", "").strip().lower() != "searxng":
        return None
    endpoint = env.get("TARS_WEB_SEARCH_ENDPOINT", "").strip()
    explicit_port = env.get("TARS_SEARXNG_PORT", "").strip()
    if not endpoint:
        endpoint = f"http://localhost:{explicit_port or '9185'}/"
    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("SearXNG endpoint must be an http(s) URL with a host")
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if not local:
        return explicit_port, endpoint, False
    if parsed.scheme != "http":
        raise ValueError("Local Compose SearXNG serves HTTP; HTTPS requires an external service")
    port = parsed.port if parsed.port is not None else 80
    if explicit_port and (not explicit_port.isdecimal() or int(explicit_port) != port):
        raise ValueError("TARS_SEARXNG_PORT conflicts with TARS_WEB_SEARCH_ENDPOINT")
    if not 1 <= port <= 65535:
        raise ValueError("SearXNG port must be between 1 and 65535")
    return str(port), endpoint, True


def bounded(
    command: list[str], timeout: float, *, cwd: Path, env: dict[str, str],
    quiet: bool = False,
) -> bool:
    """Kill the command's process group on timeout, including spawned CLI children."""
    try:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, start_new_session=True)
    except FileNotFoundError:
        print(f"Missing startup command: {command[0]}", file=sys.stderr)
        return False
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        output, _ = process.communicate()
        if not quiet:
            print(f"Startup command timed out after {timeout:g}s: {shlex.join(command)}",
                  file=sys.stderr)
            if output.strip():
                print(output.rstrip(), file=sys.stderr)
        return False
    if process.returncode != 0 and not quiet:
        print(f"Startup command exited {process.returncode}: {shlex.join(command)}",
              file=sys.stderr)
        if output.strip():
            print(output.rstrip(), file=sys.stderr)
    return process.returncode == 0


def wait_ready(command: list[str], seconds: float, *, cwd: Path, env: dict[str, str]) -> bool:
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        if bounded(command, min(3, remaining), cwd=cwd, env=env, quiet=True):
            return True
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    print(f"Service did not become ready within {seconds:g}s: {shlex.join(command)}",
          file=sys.stderr)
    return False


def startup(root: Path, env: dict[str, str]) -> dict[str, str]:
    config = configuration(env)
    if config is None:
        return {}
    port, endpoint, local = config
    exports = {"TARS_WEB_SEARCH_ENDPOINT": endpoint}
    if not local:
        print("Using externally managed SearXNG endpoint; skipping local Compose.", file=sys.stderr)
        return exports
    exports["TARS_SEARXNG_PORT"] = port
    child_env = {**env, **exports}
    options = {"cwd": root, "env": child_env}
    print(f"[+] SearXNG endpoint {endpoint}; Compose host port {port}", file=sys.stderr)
    if not bounded(["docker", "info"], 5, **options):
        print("[+] Starting Docker Desktop...", file=sys.stderr)
        if not bounded(["open", "-a", "Docker"], 10, **options):
            raise RuntimeError("Could not start Docker Desktop")
        if not wait_ready(["docker", "info"], 30, **options):
            raise RuntimeError(
                "Docker's daemon is unavailable; local SearXNG cannot start. "
                "Opening Docker Desktop did not restore daemon connectivity."
            )
    if not bounded(["docker", "compose", "version"], 5, **options):
        raise RuntimeError("Docker Compose unavailable or unresponsive")
    if not bounded(["docker", "compose", "up", "-d", "searxng"], 60, **options):
        raise RuntimeError("SearXNG Compose startup failed or exceeded 60s")
    parsed = urlsplit(endpoint)
    readiness = f"{parsed.scheme}://{parsed.netloc}/"
    if not wait_ready(["curl", "--noproxy", "*", "--connect-timeout", "1",
                       "--max-time", "2", "-sf", readiness], 20, **options):
        raise RuntimeError(f"SearXNG not ready at {readiness} within 20s")
    return exports


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    try:
        exports = startup(args.root, dict(os.environ))
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    for name, value in exports.items():
        print(f"export {name}={shlex.quote(value)}")


if __name__ == "__main__":
    main()
