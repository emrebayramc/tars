from __future__ import annotations

import functools
import os
import shlex
from typing import Any

_SHELL_RECEIPT_PREFIX = "\x1eTARS_SHELL_RECEIPT\n"


def _cmd_timeout() -> int:
    return int(os.environ.get("TARS_OS_COMMAND_TIMEOUT_SECONDS") or "60")


def local_shell_context(state: dict[str, Any] | None) -> str:
    """Name the backend's shell when Shell runs here in a non-POSIX shell."""
    from tars.local_processes import SHELL_NAME
    from tars.remote_execution_capabilities import remote_tools_for_state

    if SHELL_NAME is None or remote_tools_for_state(state) is not None:
        return ""
    return f"Shell runs commands in {SHELL_NAME} on Windows; write PowerShell syntax."


_LOGIN_SHELLS = ("/bin/zsh", "/bin/bash", "/bin/sh")


@functools.cache
def _login_shell() -> str:
    """The first login shell this machine has: zsh, else bash, else sh.

    Many Linux machines and containers have no zsh, and a missing shell
    makes every Shell call fail. All three accept ``-lc``.
    """
    return next((shell for shell in _LOGIN_SHELLS if os.access(shell, os.X_OK)), _LOGIN_SHELLS[-1])


def _login_shell_argv(command: str) -> list[str]:
    """Run ``command`` in a login shell that keeps the PATH TARS was started with.

    A login shell rebuilds PATH from the system and user profiles (macOS's
    path_helper, Homebrew's shellenv), which pushes an activated virtualenv
    or toolchain behind the system's. Put the inherited PATH back in front,
    keeping anything the profiles added after it.
    """
    from tars.local_processes import shell_argv

    inherited = os.environ.get("PATH")
    if inherited and os.name != "nt":
        command = f'export PATH={shlex.quote(inherited)}"${{PATH:+:$PATH}}"\n{command}'
    return shell_argv(command, (_login_shell(), "-lc"))


def _shell_failure_receipt(message: str) -> str:
    """Mark tool-generated Shell failures without altering successful stdout."""
    return _SHELL_RECEIPT_PREFIX + message


def _exec_bash(
    command: str,
    cwd: str,
    timeout_seconds: int | None = None,
    state: dict[str, Any] | None = None,
    *, call_id: str | None = None, explicit_timeout: bool = False,
    turn_ref: object | None = None,
) -> str:
    from tars.execution_policy import shell_execution

    effective_timeout = timeout_seconds if timeout_seconds is not None else _cmd_timeout()
    policy_denial, execution_plan = shell_execution(
        state, command, cwd, effective_timeout, call_id=call_id,
    )
    if policy_denial:
        return _shell_failure_receipt(policy_denial)
    timeout = execution_plan["timeout_seconds"] if execution_plan else effective_timeout
    from tars.local_processes import collect_local_process, start_local_process

    process_state = state if state is not None else {}
    turn_ref = process_state.get("_turn_token") if turn_ref is None else turn_ref
    managed = start_local_process(
        execution_plan["argv"] if execution_plan else _login_shell_argv(command),
        cwd, process_state, turn_ref, call_id,
        **({"env": execution_plan["env"]} if execution_plan else {}),
    )
    if managed is None:
        if call_id:
            process_state.setdefault("_shell_execution_by_source_call", {})[call_id] = {
                "state": "not_executed", "code": None, "started": False,
            }
        return _shell_failure_receipt("BLOCKED: turn cancelled before local process start.")
    stdout, stderr, outcome = collect_local_process(managed, timeout)
    process = managed.process
    if outcome["state"] in {"cancelled", "timed_out"}:
        message = (
            "CANCELLED: local command cancellation was requested."
            if outcome["state"] == "cancelled"
            else f"TIMEOUT: local command did not finish within {timeout}s."
        )
        termination = (
            "Local process-group termination was observed."
            if outcome["termination_observed"]
            else "A kill signal was sent; process-group termination is not yet confirmed."
        )
        parts = [f"{message} {termination} External work it started may continue."]
        if stdout.strip():
            parts.append(f"partial stdout:\n{stdout.rstrip()}")
        if stderr.strip():
            parts.append(f"partial stderr:\n{stderr.rstrip()}")
        parts.append("Reconcile external outcomes before repeating a possible side effect.")
        return _SHELL_RECEIPT_PREFIX + "\n\n".join(parts)
    out = (stdout or "").rstrip()
    err = (stderr or "").rstrip()
    if process.returncode != 0:
        parts = [f"Exit code: {process.returncode}"]
        if out:
            parts.append(f"stdout:\n{out}")
        if err:
            parts.append(f"stderr:\n{err}")
        if not out and not err:
            parts.append(
                "(no stdout/stderr) The command failed without output. "
                "Retry with an explicit diagnostic command "
                "(e.g., add `-v` or run a narrower check)."
            )
        return _SHELL_RECEIPT_PREFIX + "\n\n".join(parts)
    if out:
        if err:
            return _SHELL_RECEIPT_PREFIX + f"Exit code: 0\n\nstdout:\n{out}\n\nstderr:\n{err}"
        return out
    if err:
        return f"(no stdout)\nstderr:\n{err}"
    return "(command completed successfully, no output)"
