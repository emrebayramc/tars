import asyncio
import logging
import os
import platform
import traceback
from typing import Any

from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters

from tars.channels.base import ChannelAdapter, OutboundMessage
from tars.turn import concise_exception, run_turn

_log = logging.getLogger("tars.channels.telegram")

_MAX_TG_MESSAGE = 4096


def _split_message(text: str) -> list[str]:
    if len(text) <= _MAX_TG_MESSAGE:
        return [text]
    chunks: list[str] = []
    while text:
        if len(text) <= _MAX_TG_MESSAGE:
            chunks.append(text)
            break
        split_at = text.rfind("\n", 0, _MAX_TG_MESSAGE)
        if split_at == -1:
            split_at = _MAX_TG_MESSAGE
        chunks.append(text[:split_at])
        text = text[split_at:].lstrip("\n")
    return chunks


class TelegramChannel(ChannelAdapter):
    def __init__(self, *, token: str, allowed_user_ids: set[int], working_dir: str):
        self._token = token
        self._allowed = allowed_user_ids
        self._working_dir = working_dir
        self._app: Application | None = None
        self._sessions: dict[int, dict[str, Any]] = {}

    def _get_state(self, user_id: int) -> dict[str, Any]:
        if user_id not in self._sessions:
            self._sessions[user_id] = {
                "session_active": True,
                "working_dir": self._working_dir,
                "assistant_text": "",
                "user_text": "",
                "user_text_norm": "",
                "action": None,
                "action_input": None,
                "project_name": None,
                "history": [],
                "system": {
                    "os": platform.system(),
                    "platform": platform.platform(),
                    "machine": platform.machine(),
                    "home": os.path.expanduser("~"),
                },
                "pending_tool": None,
                "last_exception": "",
                "last_intent": "",
                "review_text": "",
                "current_intent": "",
            }
        return self._sessions[user_id]

    def _is_allowed(self, user_id: int) -> bool:
        return user_id in self._allowed

    async def _handle_message(self, update: Update, context: Any) -> None:
        message = update.message
        if not message or not message.text:
            return
        user_id = message.from_user.id
        if not self._is_allowed(user_id):
            _log.warning("unauthorized user: %d", user_id)
            await message.reply_text("Unauthorized.")
            return

        user_text = message.text.strip()
        if not user_text:
            return

        _log.info("telegram message from %d: %s", user_id, user_text[:120])

        state = self._get_state(user_id)
        state["history"].append({"role": "user", "content": user_text})

        await message.chat.send_action("typing")

        loop = asyncio.get_event_loop()
        decision = await loop.run_in_executor(None, run_turn, state, user_text)

        out = (state.get("assistant_text") or "").strip()
        review = (state.get("review_text") or "").strip()
        if review:
            out = f"{out}\n\n---\nReview: {review}" if out else f"Review: {review}"

        if out:
            state["history"].append({"role": "assistant", "content": out})
            state["assistant_text"] = ""
            state["review_text"] = ""

            for chunk in _split_message(out):
                await message.reply_text(chunk)
        else:
            await message.reply_text("(no output)")

        if decision and decision.action == "end":
            await message.reply_text("Session ended.")
            self._sessions.pop(user_id, None)

    async def _handle_start(self, update: Update, context: Any) -> None:
        if not update.message:
            return
        user_id = update.message.from_user.id
        if not self._is_allowed(user_id):
            await update.message.reply_text("Unauthorized.")
            return
        self._sessions.pop(user_id, None)
        await update.message.reply_text("TARS ready. Send a message.")

    async def _handle_reset(self, update: Update, context: Any) -> None:
        if not update.message:
            return
        user_id = update.message.from_user.id
        self._sessions.pop(user_id, None)
        await update.message.reply_text("Session reset.")

    async def _error_handler(self, update: object, context: Any) -> None:
        _log.error("telegram error: %s", context.error, exc_info=context.error)
        if isinstance(update, Update) and update.message:
            user_id = update.message.from_user.id
            state = self._get_state(user_id)
            state["last_exception"] = concise_exception(traceback.format_exc())
            await update.message.reply_text(f"Error: {context.error}")

    async def start(self) -> None:
        self._app = Application.builder().token(self._token).build()
        self._app.add_handler(CommandHandler("start", self._handle_start))
        self._app.add_handler(CommandHandler("reset", self._handle_reset))
        self._app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._handle_message))
        self._app.add_error_handler(self._error_handler)

        _log.info("starting telegram polling")
        await self._app.initialize()
        await self._app.start()
        await self._app.updater.start_polling(drop_pending_updates=True)

    async def stop(self) -> None:
        if self._app:
            await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()

    async def send(self, chat_id: str, message: OutboundMessage) -> None:
        if self._app:
            for chunk in _split_message(message.text):
                await self._app.bot.send_message(chat_id=int(chat_id), text=chunk)
