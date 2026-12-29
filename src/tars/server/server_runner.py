from __future__ import annotations

import os
import signal
import subprocess
import threading
from pathlib import Path

import uvicorn

from tars.agentic.integrations.chrome_pairing_config import (
    freeze_pairing_configuration,
    local_backend_binding,
)
from tars.execution_policy import startup_environment


def _take_stdin() -> int:
    """Move stdin out of reach of the processes the server starts.

    On Windows a process that inherits an input someone is reading waits for that
    read before it runs, so no model request would ever start.
    """
    stdin = os.dup(0)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    return stdin


def _stop_when_stdin_closes(stdin: int) -> None:
    # A raw read holds no lock on sys.stdin, so it cannot block interpreter exit.
    while os.read(stdin, 1024):
        pass
    # The same stop as when the app quits normally, also in the middle of a turn.
    os.kill(os.getpid(), signal.SIGTERM)


def run_server(
    *, host: str, port: int, working_dir: str, reload: bool = False, stop_with_parent: bool = False,
) -> None:
    os.environ["TARS_UI_WORKING_DIR"] = working_dir
    if reload:
        tars_src = str(Path(__file__).resolve().parent.parent.parent)
        environment = startup_environment()
        environment["TARS_CHROME_PAIRING_UI"] = freeze_pairing_configuration()
        subprocess.run(
            [
                "python",
                "-m",
                "uvicorn",
                "tars.server.server:app_factory",
                "--host",
                host,
                "--port",
                str(port),
                "--reload",
                "--reload-dir",
                tars_src,
            ],
            check=True,
            env=environment,
        )
        return

    from tars.server.server import app_factory

    # Bind first so native marker trust comes from the serving socket, not host text.
    config = uvicorn.Config(app_factory, factory=True, host=host, port=port,
                            log_level="info", timeout_graceful_shutdown=10)
    listener = config.bind_socket()
    try:
        # Lifespan runs before Uvicorn creates its asyncio server. Establish listening
        # now so discovery uses a real serving socket, not an untrusted host argument.
        listener.listen(config.backlog)
        with local_backend_binding(listener):
            if stop_with_parent:
                threading.Thread(target=_stop_when_stdin_closes, args=(_take_stdin(),), daemon=True).start()
            uvicorn.Server(config).run(sockets=[listener])
    finally:
        listener.close()
