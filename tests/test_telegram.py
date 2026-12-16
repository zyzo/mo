"""Telegram handlers with a stubbed bot: owner-only access, replies, and the approval buttons."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from assistant.runner import RunResult
from assistant.telegram_bot import TelegramSurface

OWNER = 42


@pytest.fixture
def surface(monkeypatch):
    s = TelegramSurface("123456:TEST-TOKEN", OWNER)
    bot_cls = type(s.app.bot)
    monkeypatch.setattr(bot_cls, "send_message", AsyncMock())
    monkeypatch.setattr(bot_cls, "send_chat_action", AsyncMock())
    s.runner = SimpleNamespace(run=AsyncMock(return_value=RunResult(text="hello")), resume=AsyncMock())
    return s


def message_update(chat_id: int, text: str):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        message=SimpleNamespace(text=text, reply_text=AsyncMock()),
        callback_query=None,
    )


def button_update(chat_id: int, data: str):
    query = SimpleNamespace(
        data=data, answer=AsyncMock(), edit_message_text=AsyncMock(), message=SimpleNamespace(text="Approval needed")
    )
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id), message=None, callback_query=query)


async def test_owner_message_runs_agent_and_replies(surface):
    context = SimpleNamespace(bot=surface.app.bot)
    await surface._on_message(message_update(OWNER, "hi"), context)
    surface.runner.run.assert_awaited_once_with("telegram-42", "hi")
    surface.app.bot.send_message.assert_awaited_once_with(OWNER, "hello")


async def test_stranger_is_ignored(surface):
    await surface._on_message(message_update(999, "hi"), SimpleNamespace(bot=surface.app.bot))
    surface.runner.run.assert_not_awaited()
    surface.app.bot.send_message.assert_not_awaited()
    await surface._on_button(button_update(999, "ok:1"), None)
    surface.runner.resume.assert_not_awaited()


async def test_unconfigured_bot_only_reports_chat_id(monkeypatch):
    s = TelegramSurface("123456:TEST-TOKEN", None)
    s.runner = SimpleNamespace(run=AsyncMock())
    update = message_update(7, "hi")
    await s._on_message(update, SimpleNamespace(bot=s.app.bot))
    assert "7" in update.message.reply_text.await_args.args[0]
    s.runner.run.assert_not_awaited()


async def test_approval_prompt_and_buttons(surface):
    await surface.ask_approval(5, [{"name": "send_email", "args": {"to": "a@example.com"}}])
    args, kwargs = surface.app.bot.send_message.await_args
    assert "send_email" in args[1] and "a@example.com" in args[1]
    data = [b.callback_data for b in kwargs["reply_markup"].inline_keyboard[0]]
    assert data == ["ok:5", "no:5"]

    surface.runner.resume.return_value = RunResult(text="Sent it.")
    update = button_update(OWNER, "ok:5")
    await surface._on_button(update, None)
    surface.runner.resume.assert_awaited_once_with(5, True)
    assert "Approved" in update.callback_query.edit_message_text.await_args.args[0]
    assert surface.app.bot.send_message.await_args.args == (OWNER, "Sent it.")

    surface.runner.resume.reset_mock()
    await surface._on_button(button_update(OWNER, "no:6"), None)
    surface.runner.resume.assert_awaited_once_with(6, False)
