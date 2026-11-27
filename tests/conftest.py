"""Shared fixtures: throwaway git repositories with deterministic identities and dates."""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest


class GitRepo:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.git("init", "-q", "-b", "main")
        self._counter = 0

    def git(self, *args: str, env: dict[str, str] | None = None) -> str:
        proc = subprocess.run(
            ["git", "-C", str(self.path), *args],
            env=env or self.env,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def commit(
        self,
        message: str,
        *,
        date: str = "2026-11-10T12:00:00+00:00",
        author: str = "Alice Example",
        email: str = "alice@example.com",
    ) -> str:
        self._counter += 1
        (self.path / f"file{self._counter}.txt").write_text(f"change {self._counter}\n")
        self.git("add", "-A")
        env = {
            **self.env,
            "GIT_AUTHOR_NAME": author,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": author,
            "GIT_COMMITTER_EMAIL": email,
            "GIT_AUTHOR_DATE": date,
            "GIT_COMMITTER_DATE": date,
        }
        self.git("commit", "-q", "-m", message, env=env)
        return self.git("rev-parse", "HEAD")

    def add_note(self, sha: str, text: str, ref: str = "refs/notes/ai") -> None:
        env = {
            **self.env,
            "GIT_AUTHOR_NAME": "n",
            "GIT_AUTHOR_EMAIL": "n@example.com",
            "GIT_COMMITTER_NAME": "n",
            "GIT_COMMITTER_EMAIL": "n@example.com",
        }
        self.git("notes", f"--ref={ref}", "add", "-m", text, sha, env=env)

    def write_config(self, text: str) -> None:
        (self.path / ".provex.toml").write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[GitRepo]:
    path = tmp_path / "repo"
    path.mkdir()
    yield GitRepo(path)
