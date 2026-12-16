"""Vault sync against a local bare repository standing in for the remote."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from assistant.vault_sync import VaultSync, VaultSyncError, git_env, sync_once


def git(cwd: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=Me", "-c", "user.email=me@localhost", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """A bare repo with one note, plus `laptop`, a clone that plays Obsidian Git on the Mac."""
    bare = tmp_path / "remote.git"
    bare.mkdir()
    git(bare, "init", "--bare", "-b", "main")
    laptop = tmp_path / "laptop"
    git(tmp_path, "clone", str(bare), "laptop")
    (laptop / "todo.md").write_text("- buy milk\n")
    git(laptop, "add", "-A")
    git(laptop, "commit", "-m", "first")
    git(laptop, "push", "origin", "HEAD:main")
    return bare


def test_clone_then_changes_flow_both_ways(tmp_path: Path, remote: Path):
    server, laptop = tmp_path / "server", tmp_path / "laptop"
    assert sync_once(server, str(remote)) == "cloned"
    assert (server / "todo.md").read_text() == "- buy milk\n"
    assert sync_once(server, str(remote)) == "unchanged"

    # The agent writes a note on the server; it reaches the laptop.
    (server / "Inbox").mkdir()
    (server / "Inbox" / "idea.md").write_text("# Idea\n")
    assert sync_once(server, str(remote)) == "synced"
    git(laptop, "pull", "--rebase", "origin", "main")
    assert (laptop / "Inbox" / "idea.md").exists()

    # You edit on the laptop; it reaches the server.
    (laptop / "todo.md").write_text("- buy milk\n- call Minh\n")
    git(laptop, "commit", "-am", "more")
    git(laptop, "push", "origin", "HEAD:main")
    assert sync_once(server, str(remote)) == "synced"
    assert "call Minh" in (server / "todo.md").read_text()


def test_edits_to_different_notes_merge(tmp_path: Path, remote: Path):
    server, laptop = tmp_path / "server", tmp_path / "laptop"
    sync_once(server, str(remote))
    (laptop / "a.md").write_text("from laptop\n")
    git(laptop, "add", "-A")
    git(laptop, "commit", "-m", "a")
    git(laptop, "push", "origin", "HEAD:main")
    (server / "b.md").write_text("from server\n")
    assert sync_once(server, str(remote)) == "synced"
    assert (server / "a.md").exists() and (server / "b.md").exists()
    assert "b.md" in git(remote, "ls-tree", "--name-only", "main")


def test_conflict_is_reported_once_and_nothing_is_lost(tmp_path: Path, remote: Path):
    server, laptop = tmp_path / "server", tmp_path / "laptop"
    sync_once(server, str(remote))
    (laptop / "todo.md").write_text("- laptop version\n")
    git(laptop, "commit", "-am", "laptop")
    git(laptop, "push", "origin", "HEAD:main")
    (server / "todo.md").write_text("- server version\n")

    with pytest.raises(VaultSyncError, match="two places"):
        sync_once(server, str(remote))
    assert (server / "todo.md").read_text() == "- server version\n"  # rebase aborted cleanly
    assert "laptop version" in git(remote, "show", "main:todo.md")

    vault = VaultSync(server, str(remote), git_env(None, None))
    assert "failing" in vault.run()
    assert vault.run() is None  # no repeat alert

    # Resolved by taking the remote version; sync recovers and says so.
    git(server, "reset", "--hard", "origin/main")
    assert vault.run() == "Notes sync is working again."


def test_refuses_a_non_repo_folder_with_files(tmp_path: Path, remote: Path):
    folder = tmp_path / "server"
    folder.mkdir()
    (folder / "stray.md").write_text("x")
    with pytest.raises(VaultSyncError, match="not a git repository"):
        sync_once(folder, str(remote))
    assert (folder / "stray.md").exists()


def test_ssh_options(tmp_path: Path):
    without = git_env(tmp_path / "missing", tmp_path / "known_hosts")["GIT_SSH_COMMAND"]
    assert "accept-new" in without and "known_hosts" in without and " -i " not in without
    key = tmp_path / "key"
    key.write_text("k")
    assert f"-i {key}" in git_env(key, tmp_path / "known_hosts")["GIT_SSH_COMMAND"]


def test_missing_deploy_key_is_named(tmp_path: Path):
    vault = VaultSync(tmp_path / "v", "git@example.com:me/vault.git", git_env(None, None), tmp_path / "vault_deploy_key")
    assert "no deploy key" in vault.run()
