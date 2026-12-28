"""Owned local processes and observable cancellation, separate from turn status."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field


@dataclass
class LocalProcess:
    process: subprocess.Popen
    state: dict
    owner: dict
    turn_token: object
    call_id: str | None
    cancelled: threading.Event = field(default_factory=threading.Event)
    collected: threading.Event = field(default_factory=threading.Event)
    outcome: dict = field(default_factory=lambda: {"state": "running", "code": None})

    def cancellation_requested(self):
        event = self.state.get("_local_process_cancellation")
        return (
            self.cancelled.is_set()
            or self.owner.get("_session_deleted")
            or self.owner.get("_turn_token") != self.turn_token
            or isinstance(event, threading.Event) and event.is_set()
        )


_LOCK = threading.RLock()
_RUNNING: dict[int, LocalProcess] = {}
_SHUTTING_DOWN = threading.Event()

if os.name == "nt":
    # PowerShell is the Windows shell models write most reliably; cmd quoting
    # is not composable. Prefer PowerShell 7 and fall back to the built-in 5.1.
    _WINDOWS_SHELL = shutil.which("pwsh")
    SHELL_NAME = "PowerShell 7 (pwsh)" if _WINDOWS_SHELL else "Windows PowerShell 5.1"
    _WINDOWS_SHELL = _WINDOWS_SHELL or shutil.which("powershell") or "powershell.exe"
    _PROCESS_GROUP = {
        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP,
        "encoding": "utf-8", "errors": "replace",
    }
    _TERM = _KILL = True

    def _signal_group(process, force):
        # Windows has no graceful signal for a windowless console tree, so a
        # stop request is always forceful. taskkill /T reaches descendants only
        # while the leader is alive; liveness is observed from the leader.
        if process.poll() is not None:
            return False
        if force:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=False,
            )
        return True
else:
    SHELL_NAME = None
    _PROCESS_GROUP = {"start_new_session": True}
    _TERM, _KILL = signal.SIGTERM, signal.SIGKILL

    def _signal_group(process, sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return False
        return True


def shell_argv(command, posix_shell):
    """Argv running ``command`` in the platform shell; POSIX uses ``posix_shell``."""
    if os.name == "nt":
        return [_WINDOWS_SHELL, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
    return [*posix_shell, command]


def _owner(state):
    provider = state.get("_local_process_owner")
    return provider() if callable(provider) else (
        (state.get("_objective_delegation") or {}).get("parent", state)
    )


def start_local_process(argv, cwd, state, turn_token, call_id, **kwargs):
    owner = _owner(state)
    with _LOCK:
        event = state.get("_local_process_cancellation")
        if (_SHUTTING_DOWN.is_set() or owner.get("_session_deleted") or owner.get("_turn_token") != turn_token
                or isinstance(event, threading.Event) and event.is_set()):
            return None
        process = subprocess.Popen(
            argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, **_PROCESS_GROUP, **kwargs,
        )
        managed = LocalProcess(process, state, owner, turn_token, call_id)
        _RUNNING[id(process)] = managed
        if call_id:
            state.setdefault("_shell_execution_by_source_call", {})[call_id] = {
                **managed.outcome, "started": True,
            }
        return managed


def collect_local_process(managed, timeout):
    process = managed.process
    deadline = time.monotonic() + timeout
    stopping_at = None
    reason = None
    try:
        while True:
            now = time.monotonic()
            if reason is None and (managed.cancellation_requested() or now >= deadline):
                reason = "cancelled" if managed.cancellation_requested() else "timed_out"
                _signal_group(process, _TERM)
                stopping_at = now
            if stopping_at is not None and now - stopping_at >= 2:
                _signal_group(process, _KILL)
                stopping_at = None
            try:
                stdout, stderr = process.communicate(timeout=0.1)
            except subprocess.TimeoutExpired:
                continue
            with _LOCK:
                if reason is None and managed.cancellation_requested():
                    reason = "cancelled"
                # communicate() observes only the leader and its pipes. Children
                # with redirected output can survive both it and SIGTERM.
                if reason is not None:
                    _signal_group(process, _KILL)
                managed.outcome = {
                    "state": reason or ("exited" if process.returncode >= 0 else "unknown"),
                    "code": process.returncode if reason is None else None,
                    "started": True,
                    "termination_observed": not _signal_group(process, 0),
                }
                _RUNNING.pop(id(process), None)
            return stdout, stderr, managed.outcome
    except BaseException as error:
        managed.outcome = {"state": "unknown", "code": process.poll(), "started": True}
        try:
            _signal_group(process, _KILL)
            process.wait()
            managed.outcome["termination_observed"] = not _signal_group(process, 0)
        except BaseException as cleanup_error:
            raise BaseExceptionGroup(
                "Local command failed and its termination could not be confirmed",
                [error, cleanup_error],
            )
        raise
    finally:
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
        with _LOCK:
            if managed.call_id:
                managed.state.setdefault("_shell_execution_by_source_call", {})[
                    managed.call_id
                ] = dict(managed.outcome)
            if process.poll() is not None:
                _RUNNING.pop(id(process), None)
            managed.collected.set()


def cancel_local_processes(state, turn_token, *, wait_seconds=3):
    with _LOCK:
        processes = [item for item in _RUNNING.values()
                     if item.owner is state and item.turn_token == turn_token]
    return _cancel(processes, wait_seconds)


def accept_local_processes():
    _SHUTTING_DOWN.clear()


def shut_down_local_processes():
    """Start no more commands and end the running ones: none may outlive the server unseen."""
    with _LOCK:
        _SHUTTING_DOWN.set()
        processes = list(_RUNNING.values())
    return _cancel(processes, 3)


def _cancel(processes, wait_seconds):
    for item in processes:
        item.cancelled.set()
    deadline = time.monotonic() + wait_seconds
    for item in processes:
        item.collected.wait(max(0, deadline - time.monotonic()))
    return [{
        "call_id": item.call_id,
        "termination_observed": item.outcome.get("termination_observed", False),
        "outcome": dict(item.outcome),
    } for item in processes]
