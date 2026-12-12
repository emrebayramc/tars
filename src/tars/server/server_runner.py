from __future__ import annotations

import os
import subprocess
from pathlib import Path

import uvicorn

from tars.execution_policy import startup_environment


def run_server(
    *, host: str, port: int, working_dir: str, reload: bool = False,
) -> None:
    os.environ["TARS_UI_WORKING_DIR"] = working_dir
    if reload:
        tars_src = str(Path(__file__).resolve().parent.parent.parent)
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
            env=startup_environment(),
        )
        return

    from tars.server.server import app_factory

    uvicorn.run(app_factory(), host=host, port=port, log_level="info", timeout_graceful_shutdown=10)
