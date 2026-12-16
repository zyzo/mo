"""Tools that let the agent schedule its own future runs."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from langchain_core.tools import tool

from ..db import Database, utcnow
from ..scheduler import next_cron_run, parse_run_at


def make_schedule_tools(db: Database, tz: ZoneInfo) -> list:
    @tool
    async def schedule_task(prompt: str, cron: str | None = None, run_at: str | None = None) -> str:
        """Schedule a future run of yourself.

        Give exactly one of `cron` or `run_at`.

        Args:
            prompt: Self-contained instructions for the future run. It starts in a fresh
                thread without this conversation, so include everything it needs.
            cron: 5-field cron expression in the user's timezone for a recurring task,
                e.g. "0 8 * * 1-5" for weekdays at 08:00.
            run_at: ISO date-time for a one-off task, e.g. "2027-01-05T09:00". Without an
                offset it is read in the user's timezone.
        """
        if bool(cron) == bool(run_at):
            return "Error: give exactly one of cron or run_at."
        now = utcnow()
        try:
            next_run = next_cron_run(cron, tz, now) if cron else parse_run_at(run_at, tz)
        except ValueError as exc:
            return f"Error: {exc}"
        if next_run <= now:
            return "Error: that time is in the past."
        schedule_id = await db.add_schedule(prompt, cron, next_run)
        return f"Scheduled task {schedule_id}; next run {next_run.astimezone(tz):%Y-%m-%d %H:%M %Z}."

    @tool
    async def list_tasks() -> str:
        """List the active scheduled tasks with their ids and next run times."""
        rows = await db.list_schedules()
        if not rows:
            return "No scheduled tasks."
        lines = []
        for row in rows:
            when = parse_run_at(row["next_run"], tz).astimezone(tz)
            kind = f"cron {row['cron']}" if row["cron"] else "once"
            lines.append(f"{row['id']}: {kind}, next {when:%Y-%m-%d %H:%M %Z}: {row['prompt']}")
        return "\n".join(lines)

    @tool
    async def cancel_task(task_id: int) -> str:
        """Cancel a scheduled task by its id."""
        return f"Cancelled task {task_id}." if await db.cancel_schedule(task_id) else f"No active task {task_id}."

    return [schedule_task, list_tasks, cancel_task]
