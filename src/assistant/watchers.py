"""Plain-code polling of MCP tools. The agent is only woken when a tool's output gains new items."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from langchain_core.tools import BaseTool

from .db import Database
from .mcp_tools import Watch

log = logging.getLogger(__name__)

_NOW = re.compile(r"\{now(?:([+-])(\d+)([mhd]))?\}")
_UNITS = {"m": "minutes", "h": "hours", "d": "days"}


def fill_times(value: Any, now: datetime) -> Any:
    """Replace {now}, {now+15m}, {now-1d} in argument strings with ISO date-times."""
    if isinstance(value, str):

        def stamp(match: re.Match) -> str:
            sign, amount, unit = match.groups()
            moment = now
            if sign:
                delta = timedelta(**{_UNITS[unit]: int(amount)})
                moment = now + delta if sign == "+" else now - delta
            return moment.isoformat(timespec="seconds")

        return _NOW.sub(stamp, value)
    if isinstance(value, list):
        return [fill_times(v, now) for v in value]
    if isinstance(value, dict):
        return {k: fill_times(v, now) for k, v in value.items()}
    return value


def as_text(result: Any) -> str:
    """Text of a tool result, which may be a string or a list of content blocks."""
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        parts = [b.get("text", "") if isinstance(b, dict) else str(b) for b in result]
        return "\n".join(p for p in parts if p)
    return str(result)


def items_of(text: str) -> list[str]:
    """Split a tool's output into comparable items: JSON list elements, or non-empty lines."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), None)
    if isinstance(data, list):
        return [json.dumps(item, sort_keys=True, ensure_ascii=False) for item in data]
    return [line.strip() for line in text.splitlines() if line.strip()]


async def check_watch(
    watch: Watch, tool: BaseTool, db: Database, tz: ZoneInfo, wake: Callable[[str], Awaitable[None]]
) -> int:
    """One poll. Returns how many new items were handed to the agent."""
    args = fill_times(watch.args, datetime.now(tz))
    current = items_of(as_text(await tool.ainvoke(args)))
    key = f"watch:{watch.name}"
    stored = await db.get(key)
    await db.set(key, json.dumps(current, ensure_ascii=False))
    if stored is None:
        return 0  # first poll: start from now rather than handing over everything
    previous = set(json.loads(stored))
    fresh = [item for item in current if item not in previous]
    if fresh:
        await wake(f"{watch.prompt}\n\nNew since the last check (from {watch.tool}):\n" + "\n".join(fresh))
    return len(fresh)


def strict(tool: BaseTool) -> BaseTool:
    """Copy of a tool that raises on failure, so an error message is never mistaken for new items."""
    return tool.model_copy(update={"handle_tool_error": False})


async def poll_forever(name: str, seconds: int, check: Callable[[], Awaitable[Any]]) -> None:
    while True:
        try:
            await check()
        except Exception as exc:
            log.warning("%s watcher failed: %s", name, exc)
        await asyncio.sleep(seconds)
