"""End-to-end plumbing with a scripted model: state, folders, approvals, restart."""

from __future__ import annotations

from typing import Any

from fakes import ScriptedModel, call
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from assistant.agent import build_agent
from assistant.db import Database
from assistant.runner import Runner

sent: list[dict[str, str]] = []


@tool
def send_email(to: str, subject: str, body: str) -> str:
    """Send an email."""
    sent.append({"to": to, "subject": subject, "body": body})
    return "Sent."


class Harness:
    """Opens the same database the way a fresh process would."""

    def __init__(self, settings: Any, script: list[AIMessage]) -> None:
        self.settings = settings
        self.model = ScriptedModel(script=script)
        self.approvals: list[tuple[int, list[dict[str, Any]]]] = []

    async def __aenter__(self) -> "Harness":
        self._saver_cm = AsyncSqliteSaver.from_conn_string(str(self.settings.db_path))
        saver = await self._saver_cm.__aenter__()
        self.db = await Database.open(self.settings.db_path)
        agent = build_agent(self.settings, saver, [send_email], gated=["send_email"], model=self.model)

        async def on_approval(approval_id: int, actions: list[dict[str, Any]]) -> None:
            self.approvals.append((approval_id, actions))

        self.runner = Runner(agent, self.db, self.settings.tz, on_approval)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.db.close()
        await self._saver_cm.__aexit__(*exc)


async def test_reply_and_memory_loaded(settings):
    async with Harness(settings, [AIMessage(content="Hello.")]) as h:
        result = await h.runner.run("t1", "hi")
        assert result.text == "Hello."
        prompt = "\n".join(str(m.content) for m in h.model.seen[0])
        assert "The user prefers short answers." in prompt
        assert "[now: " in prompt


async def test_thread_state_survives_restart(settings):
    async with Harness(settings, [AIMessage(content="Noted.")]) as h:
        await h.runner.run("t1", "my code word is pineapple")
    async with Harness(settings, [AIMessage(content="Pineapple.")]) as h:
        await h.runner.run("t1", "what was it?")
        assert any("pineapple" in str(m.content) for m in h.model.seen[0])


async def test_notes_written_to_vault(settings):
    script = [call("write_file", file_path="/notes/Inbox/idea.md", content="# Idea\n"), AIMessage(content="Saved.")]
    async with Harness(settings, script) as h:
        result = await h.runner.run("t1", "save an idea")
        assert result.text == "Saved."
    assert (settings.notes_dir / "Inbox" / "idea.md").read_text() == "# Idea\n"


async def test_skills_folder_is_read_only(settings):
    script = [call("write_file", file_path="/skills/x/SKILL.md", content="hack"), AIMessage(content="ok")]
    async with Harness(settings, script) as h:
        await h.runner.run("t1", "edit a skill")
    assert not (settings.skills_dir / "x").exists()


async def test_send_waits_for_approval_across_restart(settings):
    sent.clear()
    send = call("send_email", to="a@example.com", subject="Hi", body="Hello")
    async with Harness(settings, [send]) as h:
        result = await h.runner.run("t1", "email a@example.com")
        assert result.approval_id is not None
        assert h.approvals[0][1][0]["name"] == "send_email"
        assert sent == []
        blocked = await h.runner.run("t1", "another message")
        assert "pending approval" in blocked.text
        approval_id = result.approval_id

    # A new process: nothing in memory, only the SQLite file.
    async with Harness(settings, [AIMessage(content="Sent it.")]) as h:
        result = await h.runner.resume(approval_id, approve=True)
        assert result.text == "Sent it."
        assert sent == [{"to": "a@example.com", "subject": "Hi", "body": "Hello"}]
        assert await h.runner.resume(approval_id, approve=True) is None


async def test_reject_does_not_send(settings):
    sent.clear()
    send = call("send_email", to="a@example.com", subject="Hi", body="Hello")
    async with Harness(settings, [send, AIMessage(content="Okay, not sent.")]) as h:
        result = await h.runner.run("t1", "email a@example.com")
        result = await h.runner.resume(result.approval_id, approve=False)
        assert result.text == "Okay, not sent."
        assert sent == []


async def test_file_delete_is_gated(settings):
    note = settings.notes_dir / "keep.md"
    note.write_text("keep me")
    async with Harness(settings, [call("delete", file_path="/notes/keep.md")]) as h:
        result = await h.runner.run("t1", "delete keep.md")
        assert result.approval_id is not None
        assert note.exists()
