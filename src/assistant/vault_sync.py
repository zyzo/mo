"""Keeps the notes folder in step with a git repository, for hosts that cannot see your Mac.

Each pass: commit local changes, pull with rebase, push. Obsidian Git does the same on
your devices, so both sides meet in the repository.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

IDENTITY = ["-c", "user.name=Assistant", "-c", "user.email=assistant@localhost"]


class VaultSyncError(Exception):
    pass


def git_env(key: Path | None, known_hosts: Path | None) -> dict[str, str]:
    """Environment for git over SSH: trusts a host on first contact, and uses the deploy key when present."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    ssh = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
    if known_hosts is not None:
        ssh += f" -o UserKnownHostsFile={known_hosts}"
    if key is not None and key.exists():
        ssh += f" -i {key} -o IdentitiesOnly=yes"
    env["GIT_SSH_COMMAND"] = ssh
    return env


def is_ssh_url(url: str) -> bool:
    return url.startswith(("git@", "ssh://"))


CLONE_TIMEOUT = 1800  # a first clone of a large vault can take minutes
STEP_TIMEOUT = 300


def _git(path: Path, env: dict[str, str], *args: str, check: bool = True) -> subprocess.CompletedProcess:
    timeout = CLONE_TIMEOUT if args[0] == "clone" else STEP_TIMEOUT
    result = subprocess.run(
        ["git", *IDENTITY, *args], cwd=path, env=env, capture_output=True, text=True, timeout=timeout
    )
    if check and result.returncode != 0:
        raise VaultSyncError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()[:500]}")
    return result


def sync_once(path: Path, url: str, env: dict[str, str] | None = None) -> str:
    """One sync pass. Returns "cloned", "synced" or "unchanged"; raises VaultSyncError."""
    env = env or git_env(None, None)
    path.mkdir(parents=True, exist_ok=True)
    if not (path / ".git").exists():
        if any(path.iterdir()):
            raise VaultSyncError(f"{path} has files but is not a git repository; empty it or clone the vault there.")
        _git(path, env, "clone", url, ".")
        return "cloned"

    changed = False
    _git(path, env, "add", "-A")
    if _git(path, env, "status", "--porcelain").stdout.strip():
        _git(path, env, "commit", "-m", "assistant: update notes")
        changed = True

    before = _git(path, env, "rev-parse", "HEAD", check=False).stdout.strip()
    if _git(path, env, "ls-remote", "--heads", "origin").stdout.strip():
        pull = _git(path, env, "pull", "--rebase", check=False)
        if pull.returncode != 0:
            _git(path, env, "rebase", "--abort", check=False)
            raise VaultSyncError(
                "Could not merge remote note changes (the same note was edited in two places). "
                f"Resolve it in the vault repository. Details: {(pull.stderr or pull.stdout).strip()[:300]}"
            )
    after = _git(path, env, "rev-parse", "HEAD", check=False).stdout.strip()
    if after:
        _git(path, env, "push", "origin", "HEAD")
    return "synced" if changed or before != after else "unchanged"


class VaultSync:
    """Runs sync passes and reports a failure to the user once, not on every pass."""

    def __init__(self, path: Path, url: str, env: dict[str, str], key: Path | None = None) -> None:
        self.path = path
        self.url = url
        self.env = env
        self.key = key
        self.failing = False

    def run(self) -> str | None:
        """Returns a message for the user when the sync state changes, else None."""
        try:
            if is_ssh_url(self.url) and self.key is not None and not self.key.exists():
                raise VaultSyncError(
                    f"no deploy key at data/{self.key.name}. Create one and add its public half to the "
                    "vault repository with write access (see README, Vault repository)."
                )
            sync_once(self.path, self.url, self.env)
        except (VaultSyncError, subprocess.TimeoutExpired, OSError) as exc:
            log.warning("Vault sync failed: %s", exc)
            if not self.failing:
                self.failing = True
                return f"Notes sync is failing: {exc}"
            return None
        if self.failing:
            self.failing = False
            return "Notes sync is working again."
        return None
