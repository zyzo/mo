"""Telegram surface: chat with the agent and approve or reject its gated actions."""

from __future__ import annotations

import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters

from .runner import Runner, describe_actions

log = logging.getLogger(__name__)

MAX_MESSAGE = 4000


def chunks(text: str, size: int = MAX_MESSAGE) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


class TelegramSurface:
    def __init__(self, token: str, chat_id: int | None) -> None:
        self.chat_id = chat_id
        self.runner: Runner | None = None
        self.app = Application.builder().token(token).concurrent_updates(True).build()
        self.app.add_handler(MessageHandler(filters.TEXT, self._on_message))
        self.app.add_handler(CallbackQueryHandler(self._on_button))

    @property
    def thread_id(self) -> str:
        return f"telegram-{self.chat_id}"

    async def start(self) -> None:
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling()

    async def stop(self) -> None:
        await self.app.updater.stop()
        await self.app.stop()
        await self.app.shutdown()

    async def send(self, text: str) -> None:
        if self.chat_id is None or not text.strip():
            return
        for part in chunks(text):
            await self.app.bot.send_message(self.chat_id, part)

    async def ask_approval(self, approval_id: int, actions: list[dict[str, Any]]) -> None:
        if self.chat_id is None:
            return
        buttons = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Approve", callback_data=f"ok:{approval_id}"),
                    InlineKeyboardButton("Reject", callback_data=f"no:{approval_id}"),
                ]
            ]
        )
        text = "Approval needed:\n\n" + describe_actions(actions)
        await self.app.bot.send_message(self.chat_id, text[:MAX_MESSAGE], reply_markup=buttons)

    def _allowed(self, update: Update) -> bool:
        return self.chat_id is not None and update.effective_chat is not None and update.effective_chat.id == self.chat_id

    async def _on_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_chat is None:
            return
        if self.chat_id is None:
            # Setup aid: before an owner is configured, the bot only reports the chat id.
            await update.message.reply_text(
                f"Your chat ID is {update.effective_chat.id}. Put it in TELEGRAM_CHAT_ID in .env and restart."
            )
            return
        if not self._allowed(update) or self.runner is None:
            return
        try:
            await context.bot.send_chat_action(self.chat_id, ChatAction.TYPING)
            result = await self.runner.run(self.thread_id, update.message.text or "")
            await self.send(result.text)
        except Exception as exc:
            log.exception("Run failed")
            await self.send(f"Something went wrong: {exc}")

    async def _on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or not self._allowed(update) or self.runner is None:
            return
        verdict, _, raw_id = (query.data or "").partition(":")
        approve = verdict == "ok"
        await query.answer()
        try:
            original = query.message.text if query.message else ""
            await query.edit_message_text(f"{original}\n\n{'Approved' if approve else 'Rejected'}")
            result = await self.runner.resume(int(raw_id), approve)
            if result is None:
                await self.send("That approval was already handled.")
            else:
                await self.send(result.text)
        except Exception as exc:
            log.exception("Resume failed")
            await self.send(f"Something went wrong: {exc}")
