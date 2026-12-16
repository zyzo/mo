"""App tables in the same SQLite file the checkpointer uses."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prompt TEXT NOT NULL,
    cron TEXT,
    next_run TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    actions TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn

    @classmethod
    async def open(cls, path: Path | str) -> "Database":
        conn = await aiosqlite.connect(str(path))
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.executescript(SCHEMA)
        await conn.commit()
        return cls(conn)

    async def close(self) -> None:
        await self.conn.close()

    # schedules
    async def add_schedule(self, prompt: str, cron: str | None, next_run: datetime) -> int:
        cur = await self.conn.execute(
            "INSERT INTO schedules (prompt, cron, next_run, created_at) VALUES (?, ?, ?, ?)",
            (prompt, cron, iso(next_run), iso(utcnow())),
        )
        await self.conn.commit()
        return cur.lastrowid

    async def list_schedules(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM schedules WHERE enabled = 1 ORDER BY next_run")
        return [dict(r) for r in await cur.fetchall()]

    async def due_schedules(self, now: datetime) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM schedules WHERE enabled = 1 AND next_run <= ? ORDER BY next_run", (iso(now),)
        )
        return [dict(r) for r in await cur.fetchall()]

    async def reschedule(self, schedule_id: int, next_run: datetime | None) -> None:
        if next_run is None:
            await self.conn.execute("UPDATE schedules SET enabled = 0 WHERE id = ?", (schedule_id,))
        else:
            await self.conn.execute("UPDATE schedules SET next_run = ? WHERE id = ?", (iso(next_run), schedule_id))
        await self.conn.commit()

    async def cancel_schedule(self, schedule_id: int) -> bool:
        cur = await self.conn.execute("UPDATE schedules SET enabled = 0 WHERE id = ? AND enabled = 1", (schedule_id,))
        await self.conn.commit()
        return cur.rowcount > 0

    # approvals
    async def add_approval(self, thread_id: str, actions: list[dict[str, Any]]) -> int:
        cur = await self.conn.execute(
            "INSERT INTO pending_approvals (thread_id, actions, created_at) VALUES (?, ?, ?)",
            (thread_id, json.dumps(actions, default=str), iso(utcnow())),
        )
        await self.conn.commit()
        return cur.lastrowid

    async def get_approval(self, approval_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM pending_approvals WHERE id = ?", (approval_id,))
        row = await cur.fetchone()
        if row is None:
            return None
        out = dict(row)
        out["actions"] = json.loads(out["actions"])
        return out

    async def approval_for_thread(self, thread_id: str) -> int | None:
        cur = await self.conn.execute("SELECT id FROM pending_approvals WHERE thread_id = ?", (thread_id,))
        row = await cur.fetchone()
        return row["id"] if row else None

    async def delete_approval(self, approval_id: int) -> None:
        await self.conn.execute("DELETE FROM pending_approvals WHERE id = ?", (approval_id,))
        await self.conn.commit()

    # key/value
    async def get(self, key: str) -> str | None:
        cur = await self.conn.execute("SELECT value FROM kv WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else None

    async def set(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self.conn.commit()
