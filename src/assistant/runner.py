"""One entry point for every run: serialises per thread and turns interrupts into approvals."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from langgraph.types import Command

from .db import Database

log = logging.getLogger(__name__)

ApprovalCallback = Callable[[int, list[dict[str, Any]]], Awaitable[None]]


@dataclass
class RunResult:
    text: str = ""
    approval_id: int | None = None


def message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")


def describe_actions(actions: list[dict[str, Any]]) -> str:
    lines = []
    for action in actions:
        lines.append(action["name"])
        for key, value in action.get("args", {}).items():
            value = str(value)
            lines.append(f"  {key}: {value if len(value) <= 600 else value[:600] + '…'}")
    return "\n".join(lines)


class Runner:
    def __init__(self, agent: Any, db: Database, tz: ZoneInfo, on_approval: ApprovalCallback) -> None:
        self.agent = agent
        self.db = db
        self.tz = tz
        self.on_approval = on_approval
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def run(self, thread_id: str, text: str, background: bool = False) -> RunResult:
        """Send one message into a thread and run until it finishes or needs approval."""
        async with self._locks[thread_id]:
            if await self.db.approval_for_thread(thread_id) is not None:
                return RunResult(text="Answer the pending approval above first (Approve or Reject).")
            stamp = datetime.now(self.tz).strftime("%A %Y-%m-%d %H:%M %Z")
            prefix = "[background] " if background else ""
            payload = {"messages": [{"role": "user", "content": f"{prefix}[now: {stamp}]\n{text}"}]}
            return await self._invoke(thread_id, payload)

    async def resume(self, approval_id: int, approve: bool) -> RunResult | None:
        """Continue a paused thread with the user's decision. None if already handled."""
        approval = await self.db.get_approval(approval_id)
        if approval is None:
            return None
        thread_id = approval["thread_id"]
        async with self._locks[thread_id]:
            if await self.db.get_approval(approval_id) is None:
                return None
            decision = {"type": "approve"} if approve else {"type": "reject"}
            interrupts = approval["actions"]
            answers = {i["id"]: {"decisions": [decision] * len(i["actions"])} for i in interrupts}
            resume: Any = answers if len(interrupts) > 1 else next(iter(answers.values()))
            await self.db.delete_approval(approval_id)
            return await self._invoke(thread_id, Command(resume=resume))

    async def _invoke(self, thread_id: str, payload: Any) -> RunResult:
        config = {"configurable": {"thread_id": thread_id}}
        result = await self.agent.ainvoke(payload, config=config)
        pending = result.get("__interrupt__")
        if pending:
            interrupts = [
                {"id": i.id, "actions": [{"name": a["name"], "args": a["args"]} for a in i.value["action_requests"]]}
                for i in pending
            ]
            approval_id = await self.db.add_approval(thread_id, interrupts)
            await self.on_approval(approval_id, [a for i in interrupts for a in i["actions"]])
            return RunResult(approval_id=approval_id)
        messages = result.get("messages") or []
        return RunResult(text=message_text(messages[-1]) if messages else "")
