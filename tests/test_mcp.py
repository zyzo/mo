"""MCP tools end to end against a real stdio server: loading, approval policy, gating, watching."""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import ScriptedModel, call
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from assistant.agent import build_agent
from assistant.db import Database
from assistant.mcp_tools import McpConfigError, Watch, gated_names, load_config, load_tools
from assistant.runner import Runner
from assistant.watchers import check_watch, fill_times, items_of, strict

SERVER = Path(__file__).parent / "mcp_server.py"


@pytest.fixture
def mailbox(tmp_path: Path) -> Path:
    box = tmp_path / "mailbox"
    box.mkdir()
    (box / "inbox.txt").write_text("id=1 | from Linh | Contract\n")
    return box


def write_config(tmp_path: Path, extra: dict | None = None) -> Path:
    config = {
        "mcpServers": {
            "mail": {"command": sys.executable, "args": [str(SERVER)], "env": {"MAILBOX_DIR": "${MAILBOX_DIR}"}}
        },
        **(extra or {}),
    }
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps(config))
    return path


def test_config_parsing(tmp_path: Path):
    assert load_config(tmp_path / "missing.json").servers == {}
    path = tmp_path / "mcp.json"
    path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "local": {"command": "npx", "args": ["-y", "some-server"], "env": {"KEY": "${SECRET}"}},
                    "remote": {"type": "http", "url": "https://mcp.example/mcp", "headers": {"Authorization": "Bearer ${SECRET}"}},
                    "old": {"type": "sse", "url": "https://mcp.example/sse"},
                },
                "approval": {"allow": ["archive_*"], "require": ["search_*"]},
                "watch": [{"tool": "search_emails", "prompt": "Triage.", "every": 5}],
            }
        )
    )
    config = load_config(path, env={"SECRET": "s3"})
    assert config.servers["local"] == {"transport": "stdio", "command": "npx", "args": ["-y", "some-server"], "env": {"KEY": "s3"}}
    assert config.servers["remote"]["transport"] == "streamable_http"
    assert config.servers["remote"]["headers"] == {"Authorization": "Bearer s3"}
    assert config.servers["old"]["transport"] == "sse"
    assert config.watches[0].every == 30 and config.watches[0].name == "search_emails"
    with pytest.raises(McpConfigError, match="SECRET"):
        load_config(path, env={})
    path.write_text("{not json")
    with pytest.raises(McpConfigError, match="not valid JSON"):
        load_config(path, env={})


async def test_tools_load_and_approval_follows_read_only_hint(tmp_path: Path, mailbox: Path):
    env = {"MAILBOX_DIR": str(mailbox)}
    config = load_config(write_config(tmp_path), env=env)
    tools = await load_tools(config)
    assert {t.name for t in tools} == {"search_emails", "send_email", "archive_email", "broken"}
    # Not marked read-only by the server means it waits for approval.
    assert sorted(gated_names(tools, config)) == ["archive_email", "send_email"]

    overridden = load_config(
        write_config(tmp_path, {"approval": {"allow": ["archive_*"], "require": ["search_*"]}}), env=env
    )
    assert sorted(gated_names(tools, overridden)) == ["search_emails", "send_email"]


async def test_unavailable_server_is_skipped(tmp_path: Path, mailbox: Path):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["mcpServers"]["dead"] = {"command": sys.executable, "args": ["-c", "raise SystemExit(1)"]}
    path.write_text(json.dumps(raw))
    tools = await load_tools(load_config(path, env={"MAILBOX_DIR": str(mailbox)}))
    assert "search_emails" in {t.name for t in tools}


async def test_agent_uses_mcp_tools_and_send_waits_for_approval(tmp_path: Path, mailbox: Path, settings):
    config = load_config(write_config(tmp_path), env={"MAILBOX_DIR": str(mailbox)})
    tools = await load_tools(config)
    script = [
        call("search_emails", query="contract"),
        call("send_email", to="linh@example.com", subject="Re: Contract", body="Confirmed."),
        AIMessage(content="Sent."),
    ]
    model = ScriptedModel(script=script)
    approvals: list = []

    async def on_approval(approval_id, actions):
        approvals.append(actions)

    db = await Database.open(settings.db_path)
    try:
        async with AsyncSqliteSaver.from_conn_string(str(settings.db_path)) as saver:
            agent = build_agent(settings, saver, tools, gated=gated_names(tools, config), model=model)
            runner = Runner(agent, db, settings.tz, on_approval)
            result = await runner.run("t1", "confirm the contract with Linh")
            # The read-only search ran without asking and its result reached the model.
            assert any("id=1 | from Linh" in str(m.content) for m in model.seen[1])
            assert result.approval_id is not None and approvals[0][0]["name"] == "send_email"
            assert not (mailbox / "sent.txt").exists()
            result = await runner.resume(result.approval_id, approve=True)
            assert result.text == "Sent."
            assert (mailbox / "sent.txt").read_text() == "linh@example.com|Re: Contract|Confirmed.\n"
    finally:
        await db.close()


async def test_watch_wakes_agent_only_for_new_items(tmp_path: Path, mailbox: Path):
    config = load_config(write_config(tmp_path), env={"MAILBOX_DIR": str(mailbox)})
    tools = {t.name: t for t in await load_tools(config)}
    watch = Watch(name="inbox", tool="search_emails", prompt="Triage new mail.")
    tz = ZoneInfo("UTC")
    woken: list[str] = []

    async def wake(text: str) -> None:
        woken.append(text)

    db = await Database.open(tmp_path / "w.db")
    try:
        tool = strict(tools["search_emails"])
        assert await check_watch(watch, tool, db, tz, wake) == 0  # first poll sets the baseline
        assert await check_watch(watch, tool, db, tz, wake) == 0  # nothing new
        assert woken == []
        with (mailbox / "inbox.txt").open("a") as f:
            f.write("id=2 | from Minh | Lunch?\n")
        assert await check_watch(watch, tool, db, tz, wake) == 1
        assert "Triage new mail." in woken[0] and "id=2" in woken[0] and "id=1" not in woken[0]
        (mailbox / "inbox.txt").write_text("id=2 | from Minh | Lunch?\n")  # a message left the inbox
        assert await check_watch(watch, tool, db, tz, wake) == 0

        # A failing tool raises instead of being mistaken for new mail.
        failing = Watch(name="bad", tool="broken", prompt="x")
        with pytest.raises(Exception, match="mailbox offline"):
            await check_watch(failing, strict(tools["broken"]), db, tz, wake)
        assert len(woken) == 1
    finally:
        await db.close()


def test_items_and_time_placeholders():
    assert items_of('[{"id": 1}, {"id": 2}]') == ['{"id": 1}', '{"id": 2}']
    assert items_of('{"messages": [{"id": 1}], "next": null}') == ['{"id": 1}']
    assert items_of("a\n\n b \n") == ["a", "b"]
    now = datetime(2026, 12, 16, 9, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    filled = fill_times({"start": "{now}", "end": "{now+15m}", "since": ["{now-1d}"], "n": 5}, now)
    assert filled == {
        "start": "2026-12-16T09:00:00+07:00",
        "end": "2026-12-16T09:15:00+07:00",
        "since": ["2026-12-15T09:00:00+07:00"],
        "n": 5,
    }
