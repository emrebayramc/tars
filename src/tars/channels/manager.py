import logging
import os

from tars.channels.base import ChannelAdapter

_log = logging.getLogger("tars.channels.manager")


class ChannelManager:
    def __init__(self, *, working_dir: str):
        self._working_dir = working_dir
        self._channels: dict[str, ChannelAdapter] = {}

    def _discover(self) -> dict[str, ChannelAdapter]:
        channels: dict[str, ChannelAdapter] = {}

        telegram_token = os.environ.get("TARS_TELEGRAM_TOKEN", "").strip()
        if telegram_token:
            from tars.channels.telegram import TelegramChannel

            allowed_raw = os.environ.get("TARS_TELEGRAM_ALLOWED_USERS", "")
            allowed_ids: set[int] = set()
            for part in allowed_raw.split(","):
                part = part.strip()
                if part:
                    allowed_ids.add(int(part))
            if not allowed_ids:
                raise RuntimeError(
                    "TARS_TELEGRAM_ALLOWED_USERS is required when TARS_TELEGRAM_TOKEN is set: "
                    "Telegram turns run host tools, so the channel refuses to admit everyone."
                )

            channels["telegram"] = TelegramChannel(
                token=telegram_token,
                allowed_user_ids=allowed_ids,
                working_dir=self._working_dir,
            )
            _log.info("discovered telegram channel (allowed_users=%s)", allowed_ids)

        slack_token = (
            os.environ.get("SLACK_BOT_TOKEN") or os.environ.get("TARS_SLACK_BOT_TOKEN") or ""
        ).strip()
        if slack_token:
            from tars.channels.slack import SlackChannel
            from tars.slack.config import SlackClientConfig

            repo_root = (
                os.environ.get("TARS_SLACK_REPO_ROOT")
                or os.environ.get("TARS_REPO_ROOT")
                or self._working_dir
            )
            config = SlackClientConfig.from_env(repo_root=repo_root)
            channels["slack"] = SlackChannel(config=config)
            _log.info(
                "discovered slack channel (allowed_channels=%s allowed_users=%s)",
                config.allowed_channels or "any",
                config.allowed_users or "any",
            )

        return channels

    async def start_all(self) -> None:
        self._channels = self._discover()
        if not self._channels:
            _log.info("no channels configured")
            return
        for name, channel in list(self._channels.items()):
            _log.info("starting channel: %s", name)
            try:
                await channel.start()
            except Exception:
                _log.exception("channel %s failed to start", name)
                raise
            _log.info("channel %s started", name)

    async def stop_all(self) -> None:
        for name, channel in list(self._channels.items()):
            _log.info("stopping channel: %s", name)
            try:
                await channel.stop()
            except Exception:
                _log.exception("channel %s failed to stop", name)
                raise
            _log.info("channel %s stopped", name)
        self._channels.clear()

    @property
    def active_channels(self) -> list[str]:
        return list(self._channels.keys())
