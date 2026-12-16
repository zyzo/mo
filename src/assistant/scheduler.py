"""Self-run replacement for Agent Server's cron API: a table and a tick."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from croniter import croniter

from .db import Database, utcnow

log = logging.getLogger(__name__)

TICK_SECONDS = 30


def next_cron_run(cron: str, tz: ZoneInfo, after: datetime) -> datetime:
    """Next firing of a 5-field cron expression, read in the user's timezone."""
    if not croniter.is_valid(cron):
        raise ValueError(f"Invalid cron expression: {cron!r}")
    local = after.astimezone(tz)
    return croniter(cron, local).get_next(datetime).astimezone(timezone.utc)


def parse_run_at(run_at: str, tz: ZoneInfo) -> datetime:
    """Parse an ISO date-time; a value without an offset is in the user's timezone."""
    dt = datetime.fromisoformat(run_at)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


async def fire_due(db: Database, tz: ZoneInfo, run_job: Callable[[int, str], Awaitable[None]], now: datetime) -> int:
    """Start every due schedule once and move it to its next run (or retire a one-off)."""
    due = await db.due_schedules(now)
    for row in due:
        # Advance first, so a crash or a slow job never fires the same slot twice.
        next_run = next_cron_run(row["cron"], tz, now) if row["cron"] else None
        await db.reschedule(row["id"], next_run)
        asyncio.create_task(_guard(run_job, row["id"], row["prompt"]))
    return len(due)


async def _guard(run_job: Callable[[int, str], Awaitable[None]], schedule_id: int, prompt: str) -> None:
    try:
        await run_job(schedule_id, prompt)
    except Exception:
        log.exception("Scheduled task %s failed", schedule_id)


async def scheduler_loop(db: Database, tz: ZoneInfo, run_job: Callable[[int, str], Awaitable[None]]) -> None:
    while True:
        try:
            await fire_due(db, tz, run_job, utcnow())
        except Exception:
            log.exception("Scheduler tick failed")
        await asyncio.sleep(TICK_SECONDS)
