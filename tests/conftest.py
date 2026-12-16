from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from assistant.config import Settings  # noqa: E402


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(
        model="",
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        notes_dir=tmp_path / "vault",
        timezone="Asia/Ho_Chi_Minh",
        telegram_token="",
        telegram_chat_id=None,
    )
    for folder in (s.data_dir, s.memories_dir, s.skills_dir, s.notes_dir):
        folder.mkdir(parents=True)
    (s.memories_dir / "AGENTS.md").write_text("# Memory\n\nThe user prefers short answers.\n")
    return s
