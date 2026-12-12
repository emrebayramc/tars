# ruff: noqa: E402
# Startup capture intentionally precedes workspace-aware imports.
from __future__ import annotations

import logging
import os
from collections.abc import Callable

from tars.execution_policy import freeze_startup_policy

freeze_startup_policy()

from fastapi import FastAPI

from tars.logging_context import (
    LOG_DATE_FORMAT,
    LOG_FORMAT,
)
from tars.server.server_logging import attach_server_log_file


def app_factory_from_environment(make_app: Callable[..., FastAPI]) -> FastAPI:
    logging.basicConfig(
        level=logging.INFO,
        format=LOG_FORMAT,
        datefmt=LOG_DATE_FORMAT,
        force=True,
    )
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    working_dir = os.environ.get("TARS_UI_WORKING_DIR") or os.getcwd()
    attach_server_log_file(working_dir)
    from tars.agentic.model.model_catalog import require_model_configuration

    require_model_configuration()
    return make_app(working_dir=working_dir)
