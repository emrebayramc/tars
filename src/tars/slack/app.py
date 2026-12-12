from __future__ import annotations

import asyncio
import logging
import os
import shutil
import threading
from pathlib import Path

from dotenv import load_dotenv

from tars.channels.slack import SlackChannel
from tars.hooks import load_plugins
from tars.logging_context import LOG_DATE_FORMAT, LOG_FORMAT, install_logging_context
from tars.server.workspace_registry import ManagedWorkspaceStore
from tars.slack.config import SlackClientConfig
from tars.slack.git_context import ensure_repo
from tars.telemetry import setup_otel

_log = logging.getLogger(__name__)


def _sync_project_dot_tars_overlay(repo_root: Path) -> None:
    source_raw = os.environ.get("TARS_PROJECT_DOT_TARS_SOURCE", "").strip()
    if not source_raw:
        return
    source = Path(source_raw).expanduser()
    if not source.is_dir():
        _log.warning("configured TARS_PROJECT_DOT_TARS_SOURCE is not a directory: %s", source)
        return
    target = repo_root / ".tars"
    target.mkdir(parents=True, exist_ok=True)
    copied = 0
    for item in source.iterdir():
        destination = target / item.name
        if item.is_dir():
            shutil.copytree(item, destination, dirs_exist_ok=True)
        else:
            shutil.copy2(item, destination)
        copied += 1
    _log.info(
        "synced bundled .tars overlay from %s to %s (%d top-level entries)",
        source,
        target,
        copied,
    )


async def _run_channel(config: SlackClientConfig) -> None:
    channel = SlackChannel(config=config)
    try:
        await channel.start()
        await channel.wait_forever()
    finally:
        await channel.stop()


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
    install_logging_context()
    config = SlackClientConfig.from_env()
    status = ensure_repo(config)
    _sync_project_dot_tars_overlay(status.root)
    setup_otel("tars-slack", None)
    load_plugins(str(status.root))
    _log.info(
        "starting headless Slack client for repo=%s branch=%s head=%s",
        status.root,
        status.branch,
        status.head,
    )

    def _restore_managed_workspaces() -> None:
        try:
            workspaces = ManagedWorkspaceStore(
                working_dir=str(config.workspace_registry_dir),
                workspace_root=str(config.workspace_root),
            )
            workspaces.restore_ephemeral_checkouts()
        except Exception:
            _log.exception("failed restoring ephemeral managed workspaces")

    threading.Thread(
        target=_restore_managed_workspaces,
        name="tars-restore-ephemeral-workspaces",
        daemon=True,
    ).start()
    asyncio.run(_run_channel(config))


if __name__ == "__main__":
    main()
