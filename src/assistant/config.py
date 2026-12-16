"""Settings read from the environment (.env is loaded if present)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    model: str
    data_dir: Path
    workspace_dir: Path
    notes_dir: Path
    timezone: str
    telegram_token: str
    telegram_chat_id: int | None
    vault_git_url: str = ""
    vault_sync_seconds: int = 120

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "assistant.db"

    @property
    def memories_dir(self) -> Path:
        return self.data_dir / "memories"

    @property
    def skills_dir(self) -> Path:
        return self.workspace_dir / "skills"

    @property
    def vault_deploy_key(self) -> Path:
        return self.data_dir / "vault_deploy_key"

    @property
    def mcp_config(self) -> Path:
        return self.data_dir / "mcp.json"


def load() -> Settings:
    load_dotenv()
    env = os.environ
    data_dir = Path(env.get("DATA_DIR", "data")).resolve()
    chat_id = env.get("TELEGRAM_CHAT_ID", "").strip()
    settings = Settings(
        model=env.get("MODEL", "").strip(),
        data_dir=data_dir,
        workspace_dir=Path(env.get("WORKSPACE_DIR", "workspace")).resolve(),
        notes_dir=Path(env.get("NOTES_DIR") or data_dir / "vault").resolve(),
        timezone=env.get("TIMEZONE", "UTC"),
        telegram_token=env.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=int(chat_id) if chat_id else None,
        vault_git_url=env.get("VAULT_GIT_URL", "").strip(),
        vault_sync_seconds=int(env.get("VAULT_SYNC_SECONDS", "120")),
    )
    for folder in (settings.data_dir, settings.memories_dir, settings.skills_dir, settings.notes_dir):
        folder.mkdir(parents=True, exist_ok=True)
    seed = settings.memories_dir / "AGENTS.md"
    if not seed.exists():
        seed.write_text(
            "# What I know about my user\n\n"
            "Nothing recorded yet. Add durable preferences and facts here as they come up.\n"
        )
    return settings
