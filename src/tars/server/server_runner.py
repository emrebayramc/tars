from __future__ import annotations

import os
import subprocess
from pathlib import Path

import uvicorn

from tars.agentic.integrations.chrome_pairing_config import (
    freeze_pairing_configuration,
    local_backend_binding,
)
from tars.execution_policy import startup_environment


def run_server(
    *, host: str, port: int, working_dir: str, reload: bool = False,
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
            uvicorn.Server(config).run(sockets=[listener])
    finally:
        listener.close()
