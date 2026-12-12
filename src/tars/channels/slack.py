from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import traceback
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from tars.channels.base import ChannelAdapter, InboundMessage, OutboundMessage
from tars.server.confirmation import ApprovalDecision, parse_approval_decision
from tars.slack.config import SlackClientConfig
from tars.slack.renderer import render_live_progress, split_slack_text, strip_bot_mention
from tars.slack.runner import SlackTurnRunner
from tars.slack.session_store import SlackSessionLoadError, SlackSessionStore
from tars.slack.tool_approval import TOOL_APPROVAL_DELIVERY_FAILED
from tars.slack.turn_execution import SlackTurnRequest, SlackTurnResult
from tars.turn import concise_exception

_log = logging.getLogger("tars.channels.slack")
_RETRY_SLACK_CHARS = 12000
_SLACK_PROGRESS_INTERVAL_SECONDS = 8.0
_APPROVAL_ACTION_PREFIX = "tars_approval_"


def approval_actions_block(kind: str, target: str, thread_ts: str) -> dict[str, Any]:
    """Block Kit buttons whose values carry the typed approval for `target`."""
    labels = {"plan": ("Approve plan", "Reject plan"), "tool": ("Approve", "Cancel")}[kind]

    def button(decision: str, label: str) -> dict[str, Any]:
        value = {"kind": kind, "decision": decision, "target": target, "thread_ts": thread_ts}
        element = {
            "type": "button", "action_id": _APPROVAL_ACTION_PREFIX + decision,
            "text": {"type": "plain_text", "text": label}, "value": json.dumps(value),
        }
        if decision == "approve":
            element["style"] = "primary"
        return element

    return {"type": "actions", "elements": [
        button("approve", labels[0]), button("reject", labels[1]),
    ]}


def _is_msg_too_long(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if response is not None:
        getter = getattr(response, "get", None)
        if callable(getter):
            # SlackResponse.get raises ValueError when the response body is binary.
            with suppress(ValueError):
                if str(getter("error") or "") == "msg_too_long":
                    return True
    return "msg_too_long" in str(exc)


def _require_slack_bolt() -> tuple[type, type]:
    try:
        from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
        from slack_bolt.async_app import AsyncApp
    except ImportError as exc:
        raise RuntimeError(
            "Slack support requires the optional dependency: pip install 'tars[slack]'."
        ) from exc
    return AsyncApp, AsyncSocketModeHandler


class SlackChannel(ChannelAdapter):
    def __init__(
        self,
        *,
        config: SlackClientConfig,
        runner: SlackTurnRunner | None = None,
        progress_interval_seconds: float = _SLACK_PROGRESS_INTERVAL_SECONDS,
    ):
        self._config = config
        self._store = SlackSessionStore(
            working_dir=str(config.workspace_registry_dir),
            mapping_path=config.session_store_path,
        )
        self._runner = runner or SlackTurnRunner(config=config, store=self._store)
        self._progress_interval_seconds = progress_interval_seconds
        self._locks: dict[str, asyncio.Lock] = {}
        self._bot_user_id = ""
        self._app: Any | None = None
        self._client: Any | None = None
        self._handler: Any | None = None
        self._handler_task: asyncio.Task[Any] | None = None
        self._scheduler_task: asyncio.Task[Any] | None = None

    async def start(self) -> None:
        self._config.validate_slack()
        async_app_cls, socket_handler_cls = _require_slack_bolt()
        self._app = async_app_cls(token=self._config.bot_token)
        self._client = self._app.client

        auth = await self._client.auth_test()
        self._bot_user_id = str(auth.get("user_id") or "")
        _log.info("connected to Slack as bot user %s", self._bot_user_id)

        attempted = await asyncio.to_thread(self._runner.recover_scheduled_turns)
        if attempted:
            _log.info("attempted recovery for %s scheduled Slack jobs after restart", attempted)

        self._app.event("app_mention")(self._handle_app_mention)
        self._app.event("message")(self._handle_message)
        self._app.action(re.compile(f"^{_APPROVAL_ACTION_PREFIX}"))(self._handle_approval_action)

        self._handler = socket_handler_cls(self._app, self._config.app_token)
        connect_async = getattr(self._handler, "connect_async", None)
        if callable(connect_async):
            await connect_async()
            self._scheduler_task = asyncio.create_task(self._run_scheduler_loop())
            _log.info("Slack Socket Mode connection established")
            return

        start_async = getattr(self._handler, "start_async", None)
        if not callable(start_async):
            raise RuntimeError("Slack Socket Mode handler has no async start/connect method.")
        self._handler_task = asyncio.create_task(start_async())
        await asyncio.sleep(0)
        if self._handler_task.done():
            self._handler_task.result()
        self._scheduler_task = asyncio.create_task(self._run_scheduler_loop())
        _log.info("Slack Socket Mode handler started in the background")

    async def wait_forever(self) -> None:
        if self._handler_task is not None:
            await self._handler_task
            return
        await asyncio.Event().wait()

    async def stop(self) -> None:
        if self._scheduler_task is not None and not self._scheduler_task.done():
            self._scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._scheduler_task
        self._scheduler_task = None

        if self._handler is not None:
            close_async = getattr(self._handler, "close_async", None)
            if callable(close_async):
                await close_async()
            else:
                client = getattr(self._handler, "client", None)
                close = getattr(client, "close", None)
                if callable(close):
                    result = close()
                    if inspect.isawaitable(result):
                        await result

        if self._handler_task is not None and not self._handler_task.done():
            self._handler_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._handler_task
        self._handler_task = None
        self._handler = None
        self._client = None
        self._app = None

    async def send(self, chat_id: str, message: OutboundMessage) -> None:
        if self._client is None:
            raise RuntimeError("Slack channel is not started.")
        await self._send_with_client(self._client, chat_id, message)

    async def _handle_app_mention(self, event, client, ack=None):  # noqa: ANN001
        if ack:
            await ack()
        await self._handle_event(event, client, require_known_thread=False)

    async def _handle_message(self, event, client, ack=None):  # noqa: ANN001
        if ack:
            await ack()
        if event.get("subtype") or event.get("bot_id"):
            return
        thread_ts = str(event.get("thread_ts") or "")
        if not thread_ts:
            return
        key = self._thread_key(event, thread_ts)
        if not self._store.has_thread(key):
            return
        await self._handle_event(event, client, require_known_thread=True)

    async def _handle_event(self, event, client, *, require_known_thread: bool) -> None:  # noqa: ANN001
        channel_id = str(event.get("channel") or "")
        user_id = str(event.get("user") or "")
        if not self._is_allowed(channel_id=channel_id, user_id=user_id):
            return

        thread_ts = str(event.get("thread_ts") or event.get("ts") or "")
        if not channel_id or not thread_ts:
            return
        key = self._thread_key(event, thread_ts)
        if require_known_thread and not self._store.has_thread(key):
            return

        inbound = self._event_to_inbound(event)
        await self._run_thread_turn(
            client, key=key, team_id=str(event.get("team") or event.get("team_id") or ""),
            channel_id=channel_id, thread_ts=thread_ts, user_id=inbound.sender_id, text=inbound.text,
        )

    async def _handle_approval_action(self, ack, body, client, respond):  # noqa: ANN001
        await ack()
        value = json.loads(body["actions"][0]["value"])
        thread_ts = str(value.pop("thread_ts", "") or "")
        approval = parse_approval_decision(value)
        channel_id = str((body.get("channel") or {}).get("id") or "")
        user_id = str((body.get("user") or {}).get("id") or "")
        team_id = str((body.get("team") or {}).get("id") or (body.get("user") or {}).get("team_id") or "")
        if not channel_id or not thread_ts or not self._is_allowed(channel_id=channel_id, user_id=user_id):
            return
        key = SlackSessionStore.thread_key(team_id=team_id, channel_id=channel_id, thread_ts=thread_ts)
        if not self._store.has_thread(key):
            return
        await respond(
            replace_original=True,
            text=f"<@{user_id}> chose to {approval.decision} the pending {approval.kind}.",
        )
        await self._run_thread_turn(
            client, key=key, team_id=team_id, channel_id=channel_id, thread_ts=thread_ts,
            user_id=user_id, text="", approval=approval,
        )

    async def _run_thread_turn(
        self, client, *, key: str, team_id: str, channel_id: str, thread_ts: str,  # noqa: ANN001
        user_id: str, text: str, approval: ApprovalDecision | None = None,
    ) -> None:
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            working = await client.chat_postMessage(
                channel=channel_id,
                thread_ts=thread_ts,
                text="TARS is working on it…",
            )
            loop = asyncio.get_running_loop()
            progress_lines: list[str] = []

            def _store_progress(lines: list[str]) -> None:
                progress_lines[:] = lines

            def _on_progress(lines: list[str]) -> None:
                loop.call_soon_threadsafe(_store_progress, list(lines))

            progress_done = asyncio.Event()
            progress_task = asyncio.create_task(
                self._pump_working_progress(
                    client,
                    channel_id=channel_id,
                    ts=str(working["ts"]),
                    progress_lines=progress_lines,
                    done=progress_done,
                )
            )
            try:
                result = await self._run_request(
                    team_id=team_id,
                    channel_id=channel_id,
                    thread_ts=thread_ts,
                    user_id=user_id,
                    text=text,
                    on_progress=_on_progress,
                    approval=approval,
                )
            finally:
                progress_done.set()
                progress_task.cancel()
                with suppress(asyncio.CancelledError):
                    await progress_task
            await self._safe_update_message(
                client,
                channel_id=channel_id,
                ts=str(working["ts"]),
                text=(
                    "TARS paused for tool approval."
                    if result.awaiting_tool_approval else "TARS finished."
                ),
            )
            await self._send_turn_result(
                client, channel_id, thread_ts, user_id, result,
            )

    async def _run_request(
        self,
        *,
        team_id: str,
        channel_id: str,
        thread_ts: str,
        user_id: str,
        text: str,
        on_progress: Callable[[list[str]], None] | None = None,
        approval: ApprovalDecision | None = None,
    ) -> SlackTurnResult:
        try:
            return await asyncio.to_thread(
                self._runner.run,
                SlackTurnRequest(
                    team_id=team_id,
                    channel_id=channel_id,
                    thread_ts=thread_ts,
                    user_id=user_id,
                    text=text,
                    on_progress=on_progress,
                    approval=approval,
                ),
            )
        except Exception as exc:
            _log.exception("Slack turn failed")
            return SlackTurnResult(
                session_id="",
                text=f"ERROR: {type(exc).__name__}: {exc}",
                progress=concise_exception(traceback.format_exc()),
            )

    def _event_to_inbound(self, event: dict[str, Any]) -> InboundMessage:
        text = strip_bot_mention(str(event.get("text") or ""), self._bot_user_id)
        return InboundMessage(
            channel="slack",
            sender_id=str(event.get("user") or ""),
            text=text,
            attachments=self._event_attachments(event),
        )

    @staticmethod
    def _event_attachments(event: dict[str, Any]) -> list[str]:
        attachments: list[str] = []
        for file_info in event.get("files") or []:
            if not isinstance(file_info, dict):
                continue
            label = str(file_info.get("name") or file_info.get("title") or "Slack file")
            url = str(file_info.get("url_private") or file_info.get("permalink") or "")
            attachments.append(f"{label}: {url}" if url else label)
        return attachments

    def _is_allowed(self, *, channel_id: str, user_id: str) -> bool:
        if self._config.allowed_channels and channel_id not in self._config.allowed_channels:
            _log.warning("ignoring Slack event from unauthorized channel %s", channel_id)
            return False
        if self._config.allowed_users and user_id not in self._config.allowed_users:
            _log.warning("ignoring Slack event from unauthorized user %s", user_id)
            return False
        return True

    async def _run_scheduler_loop(self) -> None:
        while True:
            await asyncio.sleep(self._config.scheduler_poll_interval_seconds)
            try:
                await self._drain_due_scheduled_turns()
            except Exception:
                _log.exception("Slack scheduled-turn drain failed; retrying next poll")

    async def _drain_due_scheduled_turns(self) -> None:
        client = self._client
        if client is None:
            return
        due = await asyncio.to_thread(self._runner.claim_due_scheduled_turns, limit=3)
        for job in due:
            key = SlackSessionStore.thread_key(
                team_id=job.team_id,
                channel_id=job.channel_id,
                thread_ts=job.thread_ts,
            )
            if not self._is_allowed(channel_id=job.channel_id, user_id=job.user_id):
                await asyncio.to_thread(
                    self._runner.mark_scheduled_turn_failed,
                    job,
                    error="The requester or channel is no longer in the Slack allowlist.",
                )
                continue
            lock = self._locks.setdefault(key, asyncio.Lock())
            async with lock:
                try:
                    await client.chat_postMessage(
                        channel=job.channel_id,
                        thread_ts=job.thread_ts,
                        text=(
                            f"Scheduled job `{job.id}` started. "
                            "Running now and will report in this thread."
                        ),
                    )
                    result = await asyncio.to_thread(self._runner.run_scheduled, job)
                except Exception as exc:
                    _log.exception("scheduled Slack turn %s failed", job.id)
                    await asyncio.to_thread(
                        self._runner.mark_scheduled_turn_failed,
                        job,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    result = SlackTurnResult(
                        session_id=job.session_id,
                        text=(
                            str(exc) if isinstance(exc, SlackSessionLoadError)
                            else f"Use `scheduled {job.id}` for details."
                        ),
                        outcome="failed",
                    )
                try:
                    label = "failed" if result.outcome == "failed" else "result"
                    await self._send_turn_result(
                        client, job.channel_id, job.thread_ts, job.user_id, result,
                        prefix=f"Scheduled job `{job.id}` {label}:\n",
                    )
                except Exception:
                    _log.exception("could not deliver scheduled Slack result for %s", job.id)

    async def _pump_working_progress(
        self,
        client: Any,
        *,
        channel_id: str,
        ts: str,
        progress_lines: list[str],
        done: asyncio.Event,
    ) -> None:
        last_text = "TARS is working on it…"
        while not done.is_set():
            await asyncio.sleep(self._progress_interval_seconds)
            if done.is_set():
                return
            text = render_live_progress(progress_lines)
            if text == last_text:
                continue
            await self._safe_update_message(client, channel_id=channel_id, ts=ts, text=text)
            last_text = text

    async def _safe_update_message(
        self,
        client: Any,
        *,
        channel_id: str,
        ts: str,
        text: str,
    ) -> None:
        try:
            await client.chat_update(channel=channel_id, ts=ts, text=text)
        except Exception:
            _log.warning(
                "Slack working-message update failed; continuing to final reply",
                exc_info=True,
            )

    async def _send_turn_result(
        self, client: Any, channel_id: str, thread_ts: str, user_id: str,
        result: SlackTurnResult, *, prefix: str = "",
    ) -> None:
        text = result.text
        if result.private_approval:
            try:
                await client.chat_postEphemeral(
                    channel=channel_id, user=user_id, thread_ts=thread_ts,
                    text="A TARS tool request is ready to review in this thread.",
                    blocks=[{
                        "type": "section",
                        "text": {"type": "plain_text", "text": result.private_approval, "emoji": False},
                    }, approval_actions_block("tool", str(result.approval_turn_uid), thread_ts)],
                )
            except Exception as error:
                # Slack SDK errors may embed the request. Never log preview text.
                _log.warning("Slack private approval preview delivery failed (%s)", type(error).__name__)
                text = TOOL_APPROVAL_DELIVERY_FAILED
        await self._send_with_client(
            client, channel_id, OutboundMessage(text=prefix + text, reply_to=thread_ts),
        )
        if result.plan_approval_turn_uid:
            await client.chat_postMessage(
                channel=channel_id, thread_ts=thread_ts, text="Approve or reject this plan.",
                blocks=[approval_actions_block("plan", result.plan_approval_turn_uid, thread_ts)],
            )

    async def _send_with_client(self, client: Any, chat_id: str, message: OutboundMessage) -> None:
        text = message.text or "(no output)"
        for chunk in split_slack_text(text):
            kwargs: dict[str, Any] = {"channel": chat_id, "text": chunk or "(no output)"}
            if message.reply_to:
                kwargs["thread_ts"] = message.reply_to
            await self._post_message_with_too_long_retry(client, kwargs)

    async def _post_message_with_too_long_retry(
        self,
        client: Any,
        kwargs: dict[str, Any],
    ) -> None:
        pending = [str(kwargs.get("text") or "(no output)")]
        while pending:
            text = pending.pop(0)
            attempt_kwargs = dict(kwargs)
            attempt_kwargs["text"] = text or "(no output)"
            try:
                await client.chat_postMessage(**attempt_kwargs)
            except Exception as exc:
                if not _is_msg_too_long(exc) or len(text) <= 1:
                    raise
                retry_max = max(1, min(_RETRY_SLACK_CHARS, len(text) // 2))
                chunks = split_slack_text(text, max_chars=retry_max)
                if len(chunks) <= 1:
                    raise
                _log.warning(
                    "Slack rejected a message as too long; retrying in %s chunks",
                    len(chunks),
                )
                pending = chunks + pending

    @staticmethod
    def _thread_key(event: dict[str, Any], thread_ts: str) -> str:
        return SlackSessionStore.thread_key(
            team_id=str(event.get("team") or event.get("team_id") or ""),
            channel_id=str(event.get("channel") or ""),
            thread_ts=thread_ts,
        )
