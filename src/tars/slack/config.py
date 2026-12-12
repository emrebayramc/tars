from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _csv_set(value: str | None) -> set[str]:
    if not value:
        return set()
    return {part.strip() for part in value.split(",") if part.strip()}


@dataclass(frozen=True)
class SlackClientConfig:
    bot_token: str
    app_token: str
    repo_root: Path
    workspace_root: Path
    workspace_registry_dir: Path
    repo_url: str
    default_branch: str
    allowed_channels: set[str]
    allowed_users: set[str]
    session_store_path: Path
    scheduled_turn_store_path: Path
    scheduler_poll_interval_seconds: float
    git_user_name: str
    git_user_email: str
    git_ssh_key_path: str
    git_ssh_known_hosts_path: str
    workspace_owner_id: str = ""

    @classmethod
    def from_env(
        cls,
        *,
        repo_root: str | None = None,
    ) -> SlackClientConfig:
        root = Path(
            repo_root
            or os.environ.get("TARS_REPO_ROOT")
            or os.environ.get("TARS_SLACK_REPO_ROOT")
            or os.getcwd()
        ).expanduser()
        workspace_root = Path(
            os.environ.get("TARS_WORKSPACES_ROOT") or root.parent
        ).expanduser()
        workspace_registry_dir = Path(
            os.environ.get("TARS_WORKSPACE_REGISTRY_DIR") or root
        ).expanduser()

        store_raw = os.environ.get("TARS_SLACK_SESSION_STORE")
        store_path = (
            Path(store_raw).expanduser()
            if store_raw
            else root / ".tars" / "slack_sessions.json"
        )
        scheduled_store_raw = os.environ.get("TARS_SLACK_SCHEDULE_STORE")
        scheduled_store_path = (
            Path(scheduled_store_raw).expanduser()
            if scheduled_store_raw
            else root / ".tars" / "slack_scheduled_turns.json"
        )
        poll_interval_raw = (os.environ.get("TARS_SLACK_SCHEDULER_POLL_SECONDS") or "15").strip()
        poll_interval = max(float(poll_interval_raw), 1.0)

        return cls(
            bot_token=(
                os.environ.get("SLACK_BOT_TOKEN")
                or os.environ.get("TARS_SLACK_BOT_TOKEN")
                or ""
            ).strip(),
            app_token=(
                os.environ.get("SLACK_APP_TOKEN")
                or os.environ.get("TARS_SLACK_APP_TOKEN")
                or ""
            ).strip(),
            repo_root=root,
            workspace_root=workspace_root,
            workspace_registry_dir=workspace_registry_dir,
            repo_url=(os.environ.get("TARS_REPO_URL") or "").strip(),
            default_branch=(os.environ.get("TARS_DEFAULT_BRANCH") or "main").strip(),
            allowed_channels=_csv_set(os.environ.get("TARS_SLACK_ALLOWED_CHANNELS")),
            allowed_users=_csv_set(os.environ.get("TARS_SLACK_ALLOWED_USERS")),
            session_store_path=store_path,
            scheduled_turn_store_path=scheduled_store_path,
            scheduler_poll_interval_seconds=poll_interval,
            git_user_name=(os.environ.get("TARS_GIT_USER_NAME") or "TARS Slack Bot").strip(),
            git_user_email=(
                os.environ.get("TARS_GIT_USER_EMAIL") or "tars-bot@example.invalid"
            ).strip(),
            git_ssh_key_path=(os.environ.get("TARS_GIT_SSH_KEY_PATH") or "").strip(),
            git_ssh_known_hosts_path=(
                os.environ.get("TARS_GIT_SSH_KNOWN_HOSTS") or ""
            ).strip(),
            workspace_owner_id=(
                os.environ.get("TARS_SHARED_WORKSPACE_OWNER_ID") or ""
            ).strip(),
        )

    def validate_slack(self) -> None:
        if not self.bot_token:
            raise RuntimeError(
                "SLACK_BOT_TOKEN or TARS_SLACK_BOT_TOKEN is required for the headless "
                "Slack client."
            )
        if not self.app_token:
            raise RuntimeError(
                "SLACK_APP_TOKEN or TARS_SLACK_APP_TOKEN is required. "
                "The initial headless client uses Slack Socket Mode."
            )
        if not self.allowed_channels and not self.allowed_users:
            raise RuntimeError(
                "TARS_SLACK_ALLOWED_CHANNELS or TARS_SLACK_ALLOWED_USERS is required: "
                "Slack turns run host tools, so the client refuses to admit everyone."
            )
