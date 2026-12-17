"""Entry point: `assistant run` (always-on), `assistant chat` (local), `assistant tools` (list MCP tools),
`assistant google-login` (one-time Google sign-in for the Gmail and Calendar MCP servers)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator

from dotenv import load_dotenv
from langchain_core.tools import BaseTool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .agent import build_agent
from .config import Settings, load
from .db import Database
from .mcp_tools import McpConfig, McpConfigError, gated_names, load_config, load_tools, needs_approval
from .runner import Runner, describe_actions
from .scheduler import scheduler_loop
from .tools.notify import Outbox, make_notify_tool
from .tools.schedule import make_schedule_tools
from .vault_sync import VaultSync, git_env
from .watchers import check_watch, poll_forever, strict

log = logging.getLogger("assistant")


class App:
    def __init__(
        self, settings: Settings, db: Database, outbox: Outbox, agent: Any, mcp: McpConfig, mcp_tools: list[BaseTool]
    ) -> None:
        self.settings = settings
        self.db = db
        self.outbox = outbox
        self.agent = agent
        self.mcp = mcp
        self.mcp_tools = mcp_tools


def read_mcp_config(settings: Settings) -> McpConfig:
    try:
        return load_config(settings.mcp_config)
    except McpConfigError as exc:
        raise SystemExit(str(exc)) from exc


@asynccontextmanager
async def open_app(settings: Settings, model: Any = None) -> AsyncIterator[App]:
    if model is None and not settings.model:
        raise SystemExit("Set MODEL in .env, e.g. MODEL=anthropic:claude-sonnet-5-5")
    mcp = read_mcp_config(settings)
    if not mcp.servers:
        log.warning("No MCP servers in %s; mail and calendar are off.", settings.mcp_config)
    mcp_tools = await load_tools(mcp)
    gated = gated_names(mcp_tools, mcp)
    log.info("MCP tools: %d loaded, %d wait for approval", len(mcp_tools), len(gated))
    db = await Database.open(settings.db_path)
    outbox = Outbox()
    tools = [make_notify_tool(outbox), *make_schedule_tools(db, settings.tz), *mcp_tools]
    try:
        async with AsyncSqliteSaver.from_conn_string(str(settings.db_path)) as saver:
            agent = build_agent(settings, saver, tools, gated=gated, model=model)
            yield App(settings, db, outbox, agent, mcp, mcp_tools)
    finally:
        await db.close()


async def serve(settings: Settings) -> None:
    from .telegram_bot import TelegramSurface

    if not settings.telegram_token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in .env")
    if not settings.vault_git_url:
        raise SystemExit("Set VAULT_GIT_URL in .env to the private git repository that holds your vault")
    async with open_app(settings) as app:
        surface = TelegramSurface(settings.telegram_token, settings.telegram_chat_id)
        runner = Runner(app.agent, app.db, settings.tz, surface.ask_approval)
        surface.runner = runner
        app.outbox.send = surface.send

        def stamp() -> str:
            return datetime.now(settings.tz).strftime("%Y%m%d-%H%M%S")

        async def run_job(schedule_id: int, prompt: str) -> None:
            await runner.run(f"job-{schedule_id}-{stamp()}", prompt, background=True)

        await surface.start()
        if settings.telegram_chat_id is None:
            log.warning("TELEGRAM_CHAT_ID is not set. Message the bot to learn your chat ID.")
        tasks = [asyncio.create_task(scheduler_loop(app.db, settings.tz, run_job))]

        env = git_env(settings.vault_deploy_key, settings.data_dir / "known_hosts")
        vault = VaultSync(settings.notes_dir, settings.vault_git_url, env, settings.vault_deploy_key)

        async def sync_vault() -> None:
            message = await asyncio.to_thread(vault.run)
            if message:
                await surface.send(message)

        await sync_vault()  # notes should be present before the first run
        tasks.append(asyncio.create_task(_after(settings.vault_sync_seconds, "vault", sync_vault)))

        by_name = {tool.name: tool for tool in app.mcp_tools}
        for watch in app.mcp.watches:
            tool = by_name.get(watch.tool)
            if tool is None:
                log.error('watch "%s": no MCP tool named "%s"; skipped', watch.name, watch.tool)
                continue
            if needs_approval(tool, app.mcp):
                log.error('watch "%s": "%s" is not a read-only tool; skipped', watch.name, watch.tool)
                continue

            async def wake(text: str, name: str = watch.name) -> None:
                await runner.run(f"watch-{name}-{stamp()}", text, background=True)

            async def check(watch=watch, tool=strict(tool), wake=wake) -> None:
                await check_watch(watch, tool, app.db, settings.tz, wake)

            tasks.append(asyncio.create_task(poll_forever(watch.name, watch.every, check)))
            log.info('Watching "%s" every %ds', watch.name, watch.every)

        log.info("Assistant is running.")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        for task in tasks:
            task.cancel()
        await surface.stop()


async def _after(seconds: int, name: str, check: Any) -> None:
    """Like poll_forever, but waits first because one pass has just run."""
    await asyncio.sleep(seconds)
    await poll_forever(name, seconds, check)


async def chat(settings: Settings) -> None:
    """Talk to the agent in the terminal. Shares state, and the synced vault copy, with the service."""
    async with open_app(settings) as app:
        pending: list[int] = []

        async def on_approval(approval_id: int, actions: list[dict[str, Any]]) -> None:
            print("\nApproval needed:\n" + describe_actions(actions))
            pending.append(approval_id)

        async def show(text: str) -> None:
            print(f"\n[notify] {text}")

        app.outbox.send = show
        runner = Runner(app.agent, app.db, settings.tz, on_approval)
        while True:
            try:
                text = (await asyncio.to_thread(input, "\nyou> ")).strip()
            except EOFError:
                return
            if text in {"exit", "quit"}:
                return
            if not text:
                continue
            result = await runner.run("cli", text)
            while pending:
                answer = (await asyncio.to_thread(input, "approve? [y/N] ")).strip().lower()
                result = await runner.resume(pending.pop(), answer == "y")
            if result and result.text:
                print(f"\nassistant> {result.text}")


async def list_tools(settings: Settings) -> None:
    """Show what each MCP server offers and which tools will wait for approval."""
    mcp = read_mcp_config(settings)
    if not mcp.servers:
        print(f"No MCP servers configured in {settings.mcp_config}")
        return
    tools = await load_tools(mcp)
    for tool in sorted(tools, key=lambda t: t.name):
        mode = "needs approval" if needs_approval(tool, mcp) else "runs freely   "
        summary = (tool.description or "").strip().splitlines()[0][:80] if (tool.description or "").strip() else ""
        print(f"{mode}  {tool.name}  {summary}")
    names = {t.name for t in tools}
    for watch in mcp.watches:
        state = "ok" if watch.tool in names else "TOOL NOT FOUND"
        print(f"watch  {watch.name}: {watch.tool} every {watch.every}s  [{state}]")


def google_sign_in(env_file: Path = Path(".env")) -> None:
    """Get a Google refresh token once and save it to .env for the Gmail and Calendar MCP servers."""
    from .oauth import OAuthError, google_login

    client_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise SystemExit("Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in .env first.")
    try:
        token = google_login(client_id, client_secret)
    except OAuthError as exc:
        raise SystemExit(str(exc)) from exc
    set_env_value(env_file, "GOOGLE_OAUTH_REFRESH_TOKEN", token)
    print(f"Saved GOOGLE_OAUTH_REFRESH_TOKEN to {env_file}. Restart the assistant to use it.")


def set_env_value(env_file: Path, name: str, value: str) -> None:
    lines = env_file.read_text().splitlines() if env_file.exists() else []
    entry = f"{name}={value}"
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == name:
            lines[i] = entry
            break
    else:
        lines.append(entry)
    env_file.write_text("\n".join(lines) + "\n")


def cli() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request lines include the bot token
    parser = argparse.ArgumentParser(prog="assistant")
    parser.add_argument("command", choices=["run", "chat", "tools", "google-login"])
    args = parser.parse_args()
    if args.command == "google-login":
        load_dotenv()
        google_sign_in()
        return
    settings = load()
    if args.command == "tools":
        asyncio.run(list_tools(settings))
    elif args.command == "chat":
        asyncio.run(chat(settings))
    else:
        asyncio.run(serve(settings))


if __name__ == "__main__":
    cli()
