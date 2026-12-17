"""OAuth refresh for remote MCP servers whose bearer tokens expire."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from assistant.main import set_env_value
from assistant.mcp_tools import McpConfigError, load_config
from assistant.oauth import OAuthError, RefreshTokenAuth

TOKEN_URL = "https://oauth.example/token"


class FakeGoogle:
    """Token endpoint plus an MCP endpoint that accepts only the latest token."""

    def __init__(self) -> None:
        self.issued = 0
        self.valid: str | None = None
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            form = dict(httpx.QueryParams(request.content.decode()))
            if form.get("refresh_token") != "r1":
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.issued += 1
            self.valid = f"a{self.issued}"
            return httpx.Response(200, json={"access_token": self.valid, "expires_in": 3600})
        self.calls.append(request.headers.get("Authorization", ""))
        if request.headers.get("Authorization") != f"Bearer {self.valid}":
            return httpx.Response(401)
        return httpx.Response(200, json={"ok": True})


async def test_token_is_fetched_reused_and_refreshed_after_401():
    google = FakeGoogle()
    auth = RefreshTokenAuth("id", "secret", "r1", TOKEN_URL)
    async with httpx.AsyncClient(transport=httpx.MockTransport(google), auth=auth) as client:
        assert (await client.post("https://mcp.example/mcp")).status_code == 200
        assert (await client.post("https://mcp.example/mcp")).status_code == 200
        assert google.issued == 1  # reused while fresh

        google.valid = "revoked"  # server stops accepting the cached token
        assert (await client.post("https://mcp.example/mcp")).status_code == 200
        assert google.issued == 2 and google.calls[-1] == "Bearer a2"


async def test_expired_token_is_refreshed_before_the_call():
    google = FakeGoogle()
    auth = RefreshTokenAuth("id", "secret", "r1", TOKEN_URL)
    async with httpx.AsyncClient(transport=httpx.MockTransport(google), auth=auth) as client:
        await client.get("https://mcp.example/mcp")
        auth._expires_at = 0  # time passes
        await client.get("https://mcp.example/mcp")
    assert google.issued == 2 and google.calls == ["Bearer a1", "Bearer a2"]


async def test_bad_refresh_token_raises_a_clear_error():
    auth = RefreshTokenAuth("id", "secret", "wrong", TOKEN_URL)
    async with httpx.AsyncClient(transport=httpx.MockTransport(FakeGoogle()), auth=auth) as client:
        with pytest.raises(OAuthError, match="invalid_grant"):
            await client.get("https://mcp.example/mcp")


def test_oauth_block_in_mcp_json(tmp_path: Path):
    path = tmp_path / "mcp.json"
    spec = {"client_id": "${ID}", "client_secret": "${SECRET}", "refresh_token": "${REFRESH}"}
    path.write_text(json.dumps({"mcpServers": {"gmail": {"type": "http", "url": "https://g/mcp", "oauth": spec}}}))
    config = load_config(path, env={"ID": "i", "SECRET": "s", "REFRESH": "r"})
    auth = config.servers["gmail"]["auth"]
    assert isinstance(auth, RefreshTokenAuth) and auth.refresh_token == "r"
    with pytest.raises(McpConfigError, match="refresh_token"):
        load_config(path, env={"ID": "i", "SECRET": "s", "REFRESH": ""})


def test_set_env_value_replaces_or_appends(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("A=1\nGOOGLE_OAUTH_REFRESH_TOKEN=old\n")
    set_env_value(env, "GOOGLE_OAUTH_REFRESH_TOKEN", "new")
    set_env_value(env, "B", "2")
    assert env.read_text() == "A=1\nGOOGLE_OAUTH_REFRESH_TOKEN=new\nB=2\n"
