"""Lets background runs reach the user; the surface (Telegram, CLI) plugs in later."""

from __future__ import annotations

import logging
from typing import Awaitable, Callable

from langchain_core.tools import tool

log = logging.getLogger(__name__)


class Outbox:
    """Holds the function that delivers a message to the user."""

    def __init__(self) -> None:
        self.send: Callable[[str], Awaitable[None]] | None = None

    async def deliver(self, text: str) -> bool:
        if self.send is None:
            log.warning("No surface connected; dropped message: %s", text[:200])
            return False
        await self.send(text)
        return True


def make_notify_tool(outbox: Outbox):
    @tool
    async def notify_user(message: str) -> str:
        """Send the user a message. Use it in scheduled and background runs, where your
        final answer is not shown to anyone. Do not use it while chatting with the user."""
        return "Sent." if await outbox.deliver(message) else "Could not deliver: no surface connected."

    return notify_user
