"""Scheduler and scheduling tools, without any network."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from assistant.db import Database, utcnow
from assistant.scheduler import fire_due, next_cron_run, parse_run_at
from assistant.tools.schedule import make_schedule_tools

TZ = ZoneInfo("Asia/Ho_Chi_Minh")


@pytest.fixture
async def db(tmp_path):
    database = await Database.open(tmp_path / "t.db")
    yield database
    await database.close()


def test_cron_is_read_in_user_timezone():
    after = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)  # 07:00 in Ho Chi Minh
    assert next_cron_run("0 8 * * *", TZ, after) == datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        next_cron_run("not a cron", TZ, after)


def test_run_at_without_offset_uses_user_timezone():
    assert parse_run_at("2027-01-05T09:00", TZ) == datetime(2027, 1, 5, 2, 0, tzinfo=timezone.utc)


async def test_due_schedules_fire_once_and_advance(db):
    now = utcnow()
    once = await db.add_schedule("one-off", None, now - timedelta(minutes=1))
    recurring = await db.add_schedule("recurring", "*/5 * * * *", now - timedelta(minutes=1))
    await db.add_schedule("later", None, now + timedelta(hours=1))
    fired: list[int] = []

    async def run_job(schedule_id: int, prompt: str) -> None:
        fired.append(schedule_id)

    assert await fire_due(db, TZ, run_job, now) == 2
    await asyncio.sleep(0)
    assert sorted(fired) == [once, recurring]
    assert await fire_due(db, TZ, run_job, now) == 0
    remaining = {r["id"]: r for r in await db.list_schedules()}
    assert once not in remaining
    assert parse_run_at(remaining[recurring]["next_run"], TZ) > now


async def test_schedule_tools(db):
    schedule_task, list_tasks, cancel_task = make_schedule_tools(db, TZ)
    assert "exactly one" in await schedule_task.ainvoke({"prompt": "x"})
    assert "past" in await schedule_task.ainvoke({"prompt": "x", "run_at": "2020-01-01T00:00"})
    assert "Invalid cron" in await schedule_task.ainvoke({"prompt": "x", "cron": "nope"})
    assert "Scheduled task 1" in await schedule_task.ainvoke({"prompt": "brief", "cron": "0 8 * * 1-5"})
    assert "0 8 * * 1-5" in await list_tasks.ainvoke({})
    assert "Cancelled" in await cancel_task.ainvoke({"task_id": 1})
    assert await list_tasks.ainvoke({}) == "No scheduled tasks."


def test_telegram_chunks():
    from assistant.telegram_bot import chunks

    assert chunks("a" * 9000, 4000) == ["a" * 4000, "a" * 4000, "a" * 1000]
