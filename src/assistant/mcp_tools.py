"""Mail, calendar and anything else come from MCP servers listed in data/mcp.json.

The file uses the standard `mcpServers` layout, plus two optional sections of our own:
`approval` (which tools wait for the user's tap) and `watch` (tools polled in plain code).
A remote server may also carry an `oauth` block (client_id, client_secret, refresh_token,
optional token_url) for servers whose bearer tokens expire, such as Google's.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool

log = logging.getLogger(__name__)

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class McpConfigError(Exception):
    pass


@dataclass(frozen=True)
class Watch:
    name: str
    tool: str
    prompt: str
    args: dict[str, Any] = field(default_factory=dict)
    every: int = 300


@dataclass(frozen=True)
class McpConfig:
    servers: dict[str, dict[str, Any]] = field(default_factory=dict)
    allow: tuple[str, ...] = ()
    require: tuple[str, ...] = ()
    watches: tuple[Watch, ...] = ()


def expand(value: Any, env: dict[str, str]) -> Any:
    """Replace ${NAME} with environment values, so secrets stay in .env."""
    if isinstance(value, str):

        def lookup(match: re.Match) -> str:
            name = match.group(1)
            if name not in env:
                raise McpConfigError(f"mcp.json refers to ${{{name}}}, which is not set in the environment")
            return env[name]

        return _VAR.sub(lookup, value)
    if isinstance(value, list):
        return [expand(v, env) for v in value]
    if isinstance(value, dict):
        return {k: expand(v, env) for k, v in value.items()}
    return value


def to_connection(name: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Standard mcpServers entry to the adapter's connection settings."""
    if "command" in spec:
        connection: dict[str, Any] = {"transport": "stdio", "command": spec["command"], "args": spec.get("args", [])}
        if spec.get("env"):
            connection["env"] = spec["env"]
        return connection
    if "url" in spec:
        kind = str(spec.get("type") or spec.get("transport") or "http").lower().replace("-", "_")
        transport = "sse" if kind == "sse" else "streamable_http"
        connection = {"transport": transport, "url": spec["url"]}
        if spec.get("headers"):
            connection["headers"] = spec["headers"]
        if spec.get("oauth"):
            from .oauth import OAuthError, auth_from_spec

            try:
                connection["auth"] = auth_from_spec(name, spec["oauth"])
            except OAuthError as exc:
                raise McpConfigError(str(exc)) from exc
        return connection
    raise McpConfigError(f'MCP server "{name}" needs either "command" or "url"')


def load_config(path: Path, env: dict[str, str] | None = None) -> McpConfig:
    if not path.exists():
        return McpConfig()
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise McpConfigError(f"{path.name} is not valid JSON: {exc}") from exc
    raw = expand(raw, dict(os.environ) if env is None else env)
    servers = {name: to_connection(name, spec) for name, spec in (raw.get("mcpServers") or {}).items()}
    approval = raw.get("approval") or {}
    watches = []
    for i, entry in enumerate(raw.get("watch") or []):
        if "tool" not in entry or "prompt" not in entry:
            raise McpConfigError(f'watch entry {i + 1} needs "tool" and "prompt"')
        watches.append(
            Watch(
                name=entry.get("name") or entry["tool"],
                tool=entry["tool"],
                prompt=entry["prompt"],
                args=entry.get("args") or {},
                every=max(30, int(entry.get("every", 300))),
            )
        )
    return McpConfig(
        servers=servers,
        allow=tuple(approval.get("allow") or ()),
        require=tuple(approval.get("require") or ()),
        watches=tuple(watches),
    )


async def load_tools(config: McpConfig) -> list[BaseTool]:
    """Tools from every configured server. A server that fails is logged and skipped."""
    if not config.servers:
        return []
    from langchain_mcp_adapters.client import MultiServerMCPClient

    client = MultiServerMCPClient(config.servers)
    tools: list[BaseTool] = []
    seen: set[str] = set()
    for name in config.servers:
        try:
            found = await client.get_tools(server_name=name)
        except Exception as exc:  # a broken server must not stop the assistant
            log.error('MCP server "%s" is unavailable: %s', name, _root_cause(exc))
            continue
        for tool in found:
            if tool.name in seen:
                log.warning('MCP server "%s": tool "%s" duplicates an earlier one and was skipped', name, tool.name)
                continue
            seen.add(tool.name)
            tools.append(tool)
        log.info('MCP server "%s": %d tools', name, len(found))
    return tools


def _root_cause(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {exc}"


def needs_approval(tool: BaseTool, config: McpConfig) -> bool:
    """Gate every tool the server has not marked read-only, unless the config says otherwise."""
    if any(fnmatch(tool.name, pattern) for pattern in config.require):
        return True
    if any(fnmatch(tool.name, pattern) for pattern in config.allow):
        return False
    return not bool((tool.metadata or {}).get("readOnlyHint"))


def gated_names(tools: list[BaseTool], config: McpConfig) -> list[str]:
    return [t.name for t in tools if needs_approval(t, config)]
