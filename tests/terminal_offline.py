"""Socket-only offline boundary for the core regression suite.

``pytest.ini`` loads it for every run (``-p tests.terminal_offline``). Tests may replace provider calls
with their own local fakes; every real socket remains forbidden throughout
collection, tests, and background-worker cleanup.
"""

from __future__ import annotations

import os
import socket
import sys

import pytest

# CI's test environment: no durable Objective storage, test deployment mode.
os.environ.setdefault("TARS_OBJECTIVE_STORAGE_ENABLED", "false")
# Allow client construction without production credentials; sockets stay blocked.
os.environ["AZURE_OPENAI_API_KEY"] = "test-key"
os.environ["AZURE_OPENAI_ENDPOINT"] = "https://example.test"
os.environ["AZURE_OPENAI_API_VERSION"] = "2024-10-21"


class OfflineBoundaryViolation(BaseException):
    """Do not let production's broad Exception recovery swallow an outbound attempt."""


_ATTEMPTS: list[str] = []


def _reject(*_args, **_kwargs):
    _ATTEMPTS.append("external socket")
    raise OfflineBoundaryViolation("core regression attempted an external socket")


def _guarded(original):
    # Windows has no native socketpair: the stdlib emulates asyncio's in-process
    # self-pipe by connecting to its own loopback listener.
    def guarded(*args, **kwargs):
        if sys._getframe(1).f_code is socket.socketpair.__code__:
            return original(*args, **kwargs)
        return _reject(*args, **kwargs)

    return guarded


_GUARD = pytest.MonkeyPatch()
for _name in ("connect", "connect_ex", "sendto"):
    _GUARD.setattr(socket.socket, _name, _guarded(getattr(socket.socket, _name)))
_GUARD.setattr(socket, "create_connection", _reject)
_GUARD.setattr(socket, "getaddrinfo", _reject)

def pytest_sessionfinish(session, exitstatus):
    # Background cleanup and collection can run outside a test fixture's lifetime.
    if _ATTEMPTS:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_unconfigure(config):
    _GUARD.undo()
