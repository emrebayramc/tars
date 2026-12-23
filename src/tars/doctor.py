from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import typer
from dotenv import dotenv_values

app = typer.Typer(
    name="tars-doctor",
    help="Report local and remote TARS environment readiness without changing it.",
    no_args_is_help=False,
)


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str
    detail: str
    required: bool = False


def _configured_value(key: str, env_values: dict[str, str | None]) -> str:
    if key in os.environ:
        return os.environ[key].strip()
    return (env_values.get(key) or "").strip()


def _provider_env_groups(model: str) -> list[tuple[str, ...]]:
    if model.startswith("azure/"):
        return [("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_AD_TOKEN"), ("AZURE_OPENAI_ENDPOINT",),
                ("AZURE_OPENAI_API_VERSION",)]
    if model.startswith("anthropic/"):
        return [("ANTHROPIC_API_KEY",)]
    if model.startswith("local/"):
        return [("TARS_LOCAL_BASE_URL",)]
    if model.startswith("qwencloud/"):
        return [("QWEN_API_KEY", "OPENAI_API_KEY"), ("QWEN_API_BASE", "OPENAI_BASE_URL")]
    return [("OPENAI_API_KEY",)]


def _optional_provider_env_keys(model: str) -> tuple[str, ...]:
    if model.startswith("anthropic/"):
        return ("ANTHROPIC_BASE_URL",)
    if model.startswith("local/"):
        return ("TARS_LOCAL_API_KEY",)
    if model.startswith(("azure/", "qwencloud/")):
        return ()
    return ("OPENAI_BASE_URL",)


def _shadowed_provider_keys(model: str, env_values: dict[str, str | None]) -> list[str]:
    keys = ["TARS_AGENTIC_MODEL"]
    for group in _provider_env_groups(model):
        keys.extend(group)
    keys.extend(_optional_provider_env_keys(model))
    shadowed: list[str] = []
    for key in dict.fromkeys(keys):
        file_val = (env_values.get(key) or "").strip()
        if not file_val or key not in os.environ:
            continue
        shell_val = os.environ[key].strip()
        if shell_val != file_val:
            label = f"{key} (empty in shell)" if not shell_val else key
            shadowed.append(label)
    return shadowed


def _model_check(env_values: dict[str, str | None]) -> CheckResult:
    """Mirror the backend's startup check: TARS_AGENTIC_MODEL and its provider settings."""
    model = _configured_value("TARS_AGENTIC_MODEL", env_values)
    if not model:
        return CheckResult(
            "model provider", "error",
            "TARS_AGENTIC_MODEL is not set (azure/<deployment>, openai/<model>, "
            "anthropic/<model>, local/<model> or qwencloud/<model>)", True,
        )
    if model == "openai/your-model" or model.endswith("/your-model"):
        return CheckResult(
            "model provider", "error",
            f"{model} is a placeholder from .env.example; set a real model name", True,
        )
    groups = _provider_env_groups(model)
    missing = [
        " or ".join(group) for group in groups
        if not any(_configured_value(key, env_values) for key in group)
    ]
    if missing:
        return CheckResult(
            "model provider", "error", f"{model} needs {', '.join(missing)}", True,
        )
    if model.startswith("anthropic/") and importlib.util.find_spec("anthropic") is None:
        return CheckResult(
            "model provider", "error",
            f"{model} needs the anthropic extra (uv sync --extra anthropic)", True,
        )
    return CheckResult("model provider", "ok", f"{model} configured", True)


def _is_local_backend(url: str) -> bool:
    host = urllib.parse.urlparse(url).hostname
    if host == "localhost":
        return True
    try:
        return bool(host and ipaddress.ip_address(host).is_loopback)
    except ValueError:
        return False


def _command_result(name: str, *, required: bool) -> CheckResult:
    executable = shutil.which(name)
    if not executable:
        status = "error" if required else "warning"
        return CheckResult(name, status, "not installed", required)
    try:
        completed = subprocess.run(
            [executable, "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        status = "error" if required else "warning"
        return CheckResult(name, status, f"unavailable: {type(exc).__name__}", required)
    version = (completed.stdout or completed.stderr).strip().splitlines()
    detail = version[0] if version else f"available ({executable})"
    status = "ok" if completed.returncode == 0 else ("error" if required else "warning")
    return CheckResult(name, status, detail, required)


def _node_requirement(working_dir: Path) -> str:
    nvmrc = working_dir / "tars-code" / "vscode" / ".nvmrc"
    try:
        value = nvmrc.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    return value or "22"


def _semantic_version(value: str) -> tuple[int, int, int] | None:
    match = re.search(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", value)
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def _node_check(*, required: bool, expected: str) -> CheckResult:
    check = _command_result("node", required=required)
    if check.status != "ok":
        return check
    installed_version = _semantic_version(check.detail)
    minimum_version = _semantic_version(expected)
    if installed_version and minimum_version and installed_version < minimum_version:
        status = "error" if required else "warning"
        return CheckResult(
            "node",
            status,
            f"{check.detail}; expected Node {expected}+ for the VS Code workspace",
            required,
        )
    return CheckResult("node", "ok", f"{check.detail}; expected Node {expected}+", required)


def _http_check(
    base_url: str,
    path: str,
    *,
    api_key: str,
    timeout: float,
) -> CheckResult:
    name = f"remote{path}"
    try:
        request = urllib.request.Request(
            f"{base_url}{path}",
            headers={"Authorization": f"Bearer {api_key}"},
            method="GET",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return CheckResult(name, "error", f"HTTP {exc.code}", True)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return CheckResult(name, "error", f"unreachable: {type(exc).__name__}", True)

    if not isinstance(payload, dict):
        return CheckResult(name, "error", "invalid response: expected JSON object", True)

    status = str(payload.get("status") or "")
    if path.endswith("/ready"):
        detail = f"status={status or 'unknown'} (server only; model not probed)"
        if "loop_latency_ms" in payload:
            detail += f", loop_latency_ms={payload['loop_latency_ms']}"
        return CheckResult(name, "ok" if status == "ready" else "error", detail, True)

    detail = f"status={status or 'unknown'}"
    if "build" in payload:
        detail += f", build={payload['build']}"
    if "max_concurrent_turns" in payload:
        detail += f", max_concurrent_turns={payload['max_concurrent_turns']}"
    return CheckResult(name, "ok" if status == "ok" else "error", detail, True)


def inspect_environment(
    *,
    working_dir: Path,
    env_file: Path,
    remote_url: str = "",
    check_editor: bool = False,
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Build a machine-readable readiness report without modifying environment state."""
    try:
        env_values = dotenv_values(env_file) if env_file.is_file() else {}
    except OSError:
        env_values = {}

    checks = [
        CheckResult(
            "python",
            "ok" if sys.version_info >= (3, 11) else "error",
            ".".join(str(part) for part in sys.version_info[:3]),
            True,
        ),
        _command_result("git", required=True),
        _node_check(required=check_editor, expected=_node_requirement(working_dir)),
    ]
    checks.append(_command_result("gh", required=False))

    api_key = _configured_value("TARS_API_KEY", env_values)
    user_keys = _configured_value("TARS_USER_KEYS", env_values)
    api_key_present = bool(api_key)
    user_keys_present = bool(user_keys)
    configured_remote = remote_url.strip() or _configured_value("TARS_REMOTE_URL", env_values)

    if configured_remote:
        is_local_backend = _is_local_backend(configured_remote)
        if api_key_present:
            auth_check = CheckResult(
                "remote authentication", "ok", "TARS_API_KEY configured", True
            )
        elif user_keys_present:
            auth_check = CheckResult(
                "remote authentication",
                "error",
                (
                    "TARS_USER_KEYS is server-side configuration; set TARS_API_KEY "
                    "to an individual user key"
                ),
                True,
            )
        elif is_local_backend:
            auth_check = CheckResult(
                "remote authentication",
                "ok",
                "local backend does not require authentication",
            )
        else:
            auth_check = CheckResult(
                "remote authentication",
                "error",
                "TARS_API_KEY is missing (TARS_USER_KEYS is server-side configuration)",
                True,
            )
        checks.append(auth_check)
        base_url = configured_remote.rstrip("/")
        checks.append(
            _http_check(base_url, "/api/health", api_key=api_key, timeout=timeout)
        )
        checks.append(
            _http_check(base_url, "/api/health/ready", api_key=api_key, timeout=timeout)
        )
    else:
        checks.append(
            CheckResult(
                "remote backend",
                "skipped",
                "not configured; pass --remote-url or set TARS_REMOTE_URL",
            )
        )

    if not configured_remote:
        model_check = _model_check(env_values)
        checks.append(model_check)
        model = _configured_value("TARS_AGENTIC_MODEL", env_values)
        effective_model = model or (env_values.get("TARS_AGENTIC_MODEL") or "").strip()
        if effective_model:
            shadowed = _shadowed_provider_keys(effective_model, env_values)
            if shadowed:
                checks.append(
                    CheckResult(
                        "model provider env",
                        "warning",
                        (
                            f"{', '.join(shadowed)} set in shell environment with a different value "
                            f"than {env_file.name} (shell takes precedence; unset to use {env_file.name})"
                        ),
                    )
                )

    statuses = {check.status for check in checks}
    overall = "error" if "error" in statuses else "warning" if "warning" in statuses else "ok"
    return {
        "status": overall,
        "working_dir": str(working_dir.resolve()),
        "env_file": str(env_file.resolve()),
        "remote_configured": bool(configured_remote),
        "checks": [asdict(check) for check in checks],
    }


def _render_text(report: dict[str, Any]) -> str:
    lines = [f"TARS doctor: {report['status']}"]
    for check in report["checks"]:
        requirement = " required" if check["required"] else ""
        lines.append(f"- {check['status']}{requirement}: {check['name']} — {check['detail']}")
    return "\n".join(lines)


@app.command()
def main(
    env_file: Path = typer.Option(
        Path(".env"), "--env-file", help="Optional environment file to inspect."
    ),
    remote_url: str = typer.Option(
        "", "--remote-url", help="Backend URL to check instead of configured URLs."
    ),
    editor: bool = typer.Option(
        False, "--editor", help="Require the Node version needed by the VS Code workspace."
    ),
    timeout: float = typer.Option(
        3.0, "--timeout", min=0.1, max=30.0, help="Remote check timeout in seconds."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit a machine-readable JSON report."
    ),
) -> None:
    """Check local tools, non-secret configuration presence, and remote readiness."""
    report = inspect_environment(
        working_dir=Path.cwd(),
        env_file=env_file,
        remote_url=remote_url,
        check_editor=editor,
        timeout=timeout,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) if json_output else _render_text(report)
    typer.echo(rendered)
    if report["status"] == "error":
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
