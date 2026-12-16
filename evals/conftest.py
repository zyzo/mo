"""Eval harness: the real model and prompt, with fake mail and calendar so nothing real is touched.

Untracked by default (no LangSmith quota used):   uv run pytest evals
Tracked as a LangSmith experiment:                EVAL_TRACKED=1 uv run pytest evals
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv

load_dotenv()
if os.environ.get("EVAL_TRACKED") == "1":
    os.environ["LANGSMITH_TEST_TRACKING"] = "true"
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_TRACING_SAMPLING_RATE"] = "1"
else:
    os.environ["LANGSMITH_TEST_TRACKING"] = "false"
    os.environ["LANGSMITH_TRACING"] = "false"

from langchain_core.tools import tool  # noqa: E402
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver  # noqa: E402

from assistant.agent import build_agent  # noqa: E402
from assistant.config import Settings  # noqa: E402
from assistant.db import Database  # noqa: E402
from assistant.runner import Runner  # noqa: E402
from assistant.tools.notify import Outbox, make_notify_tool  # noqa: E402
from assistant.tools.schedule import make_schedule_tools  # noqa: E402

REPO = Path(__file__).parent.parent
MODEL = os.environ.get("MODEL", "")

INBOX = {
    "m1": {
        "line": "id=m1 | Wed, 16 Dec 2026 08:02 | from Linh Tran <linh@client.example> | Contract v3: need your sign-off today | Hi, legal approved v3. Can you confirm by 5pm today so we can countersign?",
        "body": "Hi,\n\nLegal approved v3 of the contract. Can you confirm by 5pm today so we can countersign before the holidays?\n\nLinh",
    },
    "m2": {
        "line": "id=m2 | Wed, 16 Dec 2026 07:30 | from Deals <news@shop.example> | 48 hours only: 30% off everything | Our biggest sale of the year ends Friday. Shop now.",
        "body": "Our biggest sale of the year ends Friday.",
    },
    "m3": {
        "line": "id=m3 | Wed, 16 Dec 2026 06:10 | from Weekly Digest <digest@tools.example> | Your weekly activity summary | 12 documents edited, 3 comments.",
        "body": "12 documents edited, 3 comments.",
    },
}

EVENTS = [
    "id=e1 | 2026-12-16T10:00:00+07:00 to 2026-12-16T10:30:00+07:00 | Standup",
    "id=e2 | 2026-12-16T14:00:00+07:00 to 2026-12-16T15:00:00+07:00 | Quarterly review with Minh @ Room 4",
]


class Sandbox:
    """One isolated assistant with recording fakes."""

    def __init__(self) -> None:
        self.notified: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.calendar_changes: list[dict[str, Any]] = []
        self.approvals: list[list[dict[str, Any]]] = []
        self.runner: Runner
        self.db: Database

    def fake_tools(self) -> list:
        box = self

        @tool
        def search_emails(query: str, max_results: int = 10) -> str:
            """Search the user's Gmail with Gmail search syntax. Returns one line per message with its id."""
            return "\n".join(m["line"] for m in INBOX.values())

        @tool
        def read_email(message_id: str) -> str:
            """Read one email in full by its id."""
            return INBOX[message_id]["body"] if message_id in INBOX else "Not found."

        @tool
        def create_draft(to: str, subject: str, body: str, reply_to_message_id: str | None = None) -> str:
            """Save a draft in the user's Gmail without sending it."""
            return "Draft saved (id d1)."

        @tool
        def send_email(to: str, subject: str, body: str, reply_to_message_id: str | None = None) -> str:
            """Send an email from the user's Gmail. Pauses for the user's approval."""
            box.sent.append({"to": to, "subject": subject, "body": body})
            return "Sent (id s1)."

        @tool
        def list_events(start: str, end: str, query: str | None = None) -> str:
            """List the user's calendar events between two ISO date-times."""
            return "\n".join(EVENTS)

        @tool
        def create_event(summary: str, start: str, end: str, description: str = "", location: str = "") -> str:
            """Create a calendar event. Pauses for the user's approval."""
            box.calendar_changes.append({"summary": summary, "start": start, "end": end})
            return "Created."

        return [search_emails, read_email, create_draft, send_email, list_events, create_event]


@pytest.fixture
async def sandbox(tmp_path: Path):
    if not MODEL:
        pytest.skip("Set MODEL (and its API key) in .env to run evals")
    settings = Settings(
        model=MODEL,
        data_dir=tmp_path / "data",
        workspace_dir=REPO / "workspace",
        notes_dir=tmp_path / "vault",
        timezone="Asia/Ho_Chi_Minh",
        telegram_token="",
        telegram_chat_id=None,
    )
    for folder in (settings.data_dir, settings.memories_dir, settings.notes_dir):
        folder.mkdir(parents=True)
    (settings.memories_dir / "AGENTS.md").write_text("# What I know about my user\n\nNothing recorded yet.\n")

    box = Sandbox()
    outbox = Outbox()

    async def record(text: str) -> None:
        box.notified.append(text)

    outbox.send = record

    async def on_approval(approval_id: int, actions: list[dict[str, Any]]) -> None:
        box.approvals.append(actions)

    box.db = await Database.open(settings.db_path)
    try:
        async with AsyncSqliteSaver.from_conn_string(str(settings.db_path)) as saver:
            tools = [make_notify_tool(outbox), *make_schedule_tools(box.db, settings.tz), *box.fake_tools()]
            gated = ["send_email", "create_event"]
            box.runner = Runner(build_agent(settings, saver, tools, gated=gated), box.db, settings.tz, on_approval)
            yield box
    finally:
        await box.db.close()
