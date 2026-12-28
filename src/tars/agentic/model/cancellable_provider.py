"""Killable boundary for synchronous provider calls owned by an agent turn."""

from __future__ import annotations

import logging
import multiprocessing
import os
import sys
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

import httpx

from tars import model_provider
from tars.agentic.model.llm_retry import TurnModelCancelledError
from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated
from tars.llm_request_capture import request_capture

_log = logging.getLogger("tars.agentic")

provider_turn_context: ContextVar[tuple[dict[str, Any], object] | None] = ContextVar(
    "provider_turn_context", default=None,
)


def _provider_context():
    """Start request processes from a preloaded fork server where the platform has one.

    A spawned process re-imports the provider stack on every model call (about half a
    second each); forking from a server that imported it once starts in milliseconds.
    Children still get the caller's environment (see ``_provider_worker``) and its cwd
    and import path (multiprocessing's preparation data), as a spawned process would.
    """
    global _CONTEXT
    if _CONTEXT is None:
        if "forkserver" in multiprocessing.get_all_start_methods():
            ctx = multiprocessing.get_context("forkserver")
            ctx.set_forkserver_preload([__name__, *_FORKSERVER_PRELOAD])
        else:
            ctx = multiprocessing.get_context("spawn")
        _CONTEXT = ctx
    return _CONTEXT


# The OpenAI client loads its responses resource and stream types lazily, on the first
# ``client.responses`` access: about 0.4 s that every request process would pay before
# sending. Importing them in the fork server pays it once.
_FORKSERVER_PRELOAD = (
    "tars.agentic.model.responses_stream",
    "openai.resources.responses",
    "openai.lib.streaming.responses",
)

_CONTEXT = None


def _discard_unwritable_output() -> None:
    """Point stdout and stderr at the null device once they can't be written.

    Starting a process flushes both. A server that outlives its terminal window keeps
    output it can never write, so every flush, and with it every model call, would fail.
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is None or stream.closed:
            continue
        try:
            stream.flush()
        except OSError as exc:
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, stream.fileno())
            os.close(null)
            _log.warning("%s can't be written (%s); discarding its output from now on", stream.name, exc)


def _start_provider_process(ctx, args):
    _discard_unwritable_output()
    process = ctx.Process(target=_provider_worker, args=args)
    try:
        process.start()
    except OSError:
        # The fork server listens on a Unix socket under the temp directory, and a
        # long TMPDIR can exceed the platform's socket path limit. A spawned process
        # needs no socket, so fall back to spawn for this and every later call.
        if ctx.get_start_method() != "forkserver":
            raise
        global _CONTEXT
        _CONTEXT = multiprocessing.get_context("spawn")
        process = _CONTEXT.Process(target=_provider_worker, args=args)
        process.start()
    return process


def _provider_worker(
    connection: Any, kwargs: dict[str, Any], timeout: float, stream: bool,
    environ: dict[str, str] | None = None,
) -> None:
    if environ is not None:
        os.environ.clear()
        os.environ.update(environ)
    try:
        capture = kwargs.get("request_capture")
        if capture is not None:
            kwargs = {**kwargs, "request_capture": replace(
                capture,
                on_failure=lambda failure: connection.send(("capture_failure", failure)),
            )}
        if stream:
            from tars.agentic.model.responses_stream import consume_stream

            result = consume_stream(
                kwargs, lambda event: connection.send(("event", event)), timeout,
            )
        else:
            result = model_provider.responses(**kwargs)
        connection.send(("result", result))
    except Exception as exc:
        if isinstance(exc, model_provider.APIError):
            connection.send(("provider_error", (
                type(exc).__name__, str(exc), exc.model, exc.llm_provider, exc.status_code, exc.code,
                exc.usage,
            )))
        elif isinstance(exc, TimeoutError):
            connection.send(("timeout", str(exc)))
        elif isinstance(exc, httpx.TransportError):
            connection.send(("transport_error", (type(exc).__name__, str(exc))))
        else:
            connection.send(("error", (type(exc).__name__, str(exc))))
    finally:
        connection.close()


def run_cancellable_provider(
    kwargs: dict[str, Any], state: dict[str, Any], turn_ref: object,
    timeout: float, *, stream: bool, emit: Callable[[dict[str, Any]], None] | None = None,
    cancellation_event: Any = None,
) -> Any:
    """Terminate the local request process before releasing a cancelled turn."""
    def cancelled():
        return _turn_was_invalidated(state, turn_ref) or (
            cancellation_event is not None and cancellation_event.is_set()
        )

    if cancelled():
        raise TurnModelCancelledError()
    capture = kwargs.get("request_capture") or request_capture(
        state, "recovery" if not stream else "agent",
    )
    # Only attribution crosses spawn; the worker reports failures over the existing pipe.
    kwargs = {**kwargs, "request_capture": replace(capture, on_failure=None) if capture else None}
    ctx = _provider_context()
    reader, writer = ctx.Pipe(duplex=False)
    try:
        process = _start_provider_process(
            ctx, (writer, kwargs, timeout, stream, dict(os.environ)),
        )
    finally:
        writer.close()
    deadline = time.monotonic() + timeout
    try:
        # A worker can send its final message and exit just after poll times out.
        # Only pipe EOF, not process liveness, proves no response remains to read.
        while True:
            if cancelled():
                raise TurnModelCancelledError()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Provider call exceeded {timeout}s deadline")
            if reader.poll(min(0.1, remaining)):
                try:
                    kind, payload = reader.recv()
                except EOFError as exc:
                    raise RuntimeError("Provider process exited without a response") from exc
                if cancelled():
                    raise TurnModelCancelledError()
                if kind == "capture_failure":
                    if capture is None or capture.on_failure is None:
                        raise RuntimeError("Provider capture failure has no reporting sink")
                    capture.on_failure(payload)
                elif kind == "event":
                    if emit is not None:
                        emit(payload)
                elif kind == "result":
                    return payload
                elif kind == "provider_error":
                    name, message, model, provider, status_code, code, usage = payload
                    cls = getattr(model_provider.exceptions, name, None)
                    if cls is None or not issubclass(cls, model_provider.APIError):
                        raise RuntimeError(f"{name}: {message}")
                    raise cls(
                        message, model=model, llm_provider=provider, status_code=status_code, code=code,
                        usage=usage,
                    )
                elif kind == "timeout":
                    raise TimeoutError(payload)
                elif kind == "transport_error":
                    name, message = payload
                    cls = getattr(httpx, name, None)
                    if isinstance(cls, type) and issubclass(cls, httpx.TransportError):
                        raise cls(message)
                    raise ConnectionError(f"{name}: {message}")
                else:
                    name, message = payload
                    raise RuntimeError(f"{name}: {message}")
    finally:
        if process.is_alive():
            process.terminate()
            process.join(1)
            if process.is_alive():
                process.kill()
        process.join()
        reader.close()


def consume_turn_stream(kwargs: dict[str, Any], emit: Callable, timeout: float) -> Any:
    context = provider_turn_context.get()
    if context is None:
        raise RuntimeError("Provider call requires a turn context")
    state, turn_ref = context
    return run_cancellable_provider(kwargs, state, turn_ref, timeout, stream=True, emit=emit)
