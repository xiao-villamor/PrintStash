"""A new checkout is ready for tests, and leaves the main one as it was."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT


class Repository:
    def __init__(self, root: Path) -> None:
        self.main = root / "PrintStash"
        self.bin = root / "bin"
        self.bin.mkdir()
        for name in ("scripts/worktree.py", "scripts/agent_hooks/refuse_sleep.py"):
            target = self.main / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO_ROOT / name, target)
        (self.main / "scripts/test_map.py").write_text("raise SystemExit(1)\n")
        for directory in ("backend", "frontend"):
            (self.main / directory).mkdir()
            (self.main / directory / "kept").touch()
        self.tool("uv", 'echo "$*" > installed')
        self.tool("pnpm", 'echo "$*" >> installed')
        self.git("init", "-q", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def tool(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def git(self, *arguments: str) -> str:
        identity = ("-c", "user.name=a", "-c", "user.email=a@example.com")
        return subprocess.run(
            ["git", *identity, *arguments],
            cwd=self.main,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def make(self, branch: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "scripts/worktree.py",
                branch,
                "--base",
                "main",
                *arguments,
            ],
            cwd=self.main,
            env={**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            text=True,
        )


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(tmp_path)


class TestWorktree:
    def test_installs_both_sides_on_a_new_branch(self, repository):
        result = repository.make("fix/12-weight")
        checkout = repository.main.with_name("PrintStash-12-weight")

        assert result.returncode == 0, result.stderr
        assert (checkout / ".git").is_file()
        assert "fix/12-weight" in repository.git("branch")
        assert "--locked" in (checkout / "backend/installed").read_text()
        assert "tsr generate" in (checkout / "frontend/installed").read_text()
        assert (checkout / "reports/tmp").is_dir()
        assert f"TMPDIR={checkout}/reports/tmp" in result.stdout

    def test_the_declared_hook_refuses_a_waiting_command(self, repository):
        repository.make("fix/12-weight")

        assert '"deny"' in self._hook(repository).stdout

    def test_a_branch_without_the_hook_refuses_nothing(self, repository):
        """Claude Code would read the exit status of a missing script as a refusal."""
        repository.make("fix/12-weight")
        checkout = repository.main.with_name("PrintStash-12-weight")
        (checkout / "scripts/agent_hooks/refuse_sleep.py").unlink()

        answer = self._hook(repository)

        assert (answer.returncode, answer.stdout) == (0, "")

    @staticmethod
    def _hook(repository: Repository) -> subprocess.CompletedProcess[str]:
        checkout = repository.main.with_name("PrintStash-12-weight")
        settings = json.loads((checkout / ".claude/settings.local.json").read_text())
        [declared] = settings["hooks"]["PreToolUse"]
        assert declared["matcher"] == "Bash"
        return subprocess.run(
            declared["hooks"][0]["command"],
            shell=True,
            input='{"tool_name": "Bash", "tool_input": {"command": "sleep 600"}}',
            capture_output=True,
            text=True,
        )

    def test_a_failed_install_is_named(self, repository):
        repository.tool("uv", "echo no network; exit 1")

        result = repository.make("fix/12-weight")

        assert result.returncode == 1
        assert "no network" in result.stderr
        assert "uv sync" in result.stderr

    def test_refuses_a_directory_that_exists(self, repository):
        taken = repository.main.with_name("PrintStash-12-weight")
        taken.mkdir()
        (taken / "work").write_text("mine")

        assert repository.make("fix/12-weight").returncode == 2
        assert (taken / "work").read_text() == "mine"
        assert "12-weight" not in repository.git("branch")
