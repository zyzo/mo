"""A tiny real MCP server (stdio) standing in for a mail server in tests."""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

BOX = Path(os.environ["MAILBOX_DIR"])
mcp = FastMCP("fake-mail")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def search_emails(query: str = "") -> str:
    """Search the mailbox. Returns one line per message."""
    return (BOX / "inbox.txt").read_text()


@mcp.tool()
def send_email(to: str, subject: str, body: str) -> str:
    """Send an email."""
    with (BOX / "sent.txt").open("a") as f:
        f.write(f"{to}|{subject}|{body}\n")
    return "Sent."


@mcp.tool()
def archive_email(message_id: str) -> str:
    """Archive a message (no read-only hint declared)."""
    return "Archived."


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def broken() -> str:
    """Always fails."""
    raise RuntimeError("mailbox offline")


if __name__ == "__main__":
    mcp.run()
