"""The early answer runs the tests a change edits, and never replaces the full suites.

`scripts/ci_first_tests.py` chooses them. A test it forgets only arrives later, but a
choice that failed without saying so would show an early green nobody earned.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/ci_first_tests.py"


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=ci", "-c", "user.email=ci@example.com", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A checkout with the two scripts and one backend test, already committed."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    for name in ("ci_first_tests.py", "ci_selection.py"):
        (root / "scripts" / name).write_bytes(
            (REPO_ROOT / "scripts" / name).read_bytes()
        )
    _write(root, "backend/tests/unit/test_old.py")
    _git(tmp_path, "init", "-q", str(root))
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    return root


def _write(root: Path, path: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text("changed\n")


def _run(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "scripts/ci_first_tests.py", *arguments],
        cwd=root,
        env={**os.environ, "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )


def _runner(root: Path, status: int) -> None:
    """Stand in for the backend test lane: it says what it got and how it ended."""
    script = root / "backend/scripts/test.sh"
    script.parent.mkdir(parents=True)
    script.write_text(f'#!/bin/sh\necho "$@"\nexit {status}\n')
    script.chmod(0o755)


class TestTargets:
    @pytest.mark.parametrize(
        ("group", "path", "expected"),
        [
            pytest.param(
                "python",
                "backend/tests/unit/test_new.py",
                ["tests/unit/test_new.py"],
                id="backend-test",
            ),
            pytest.param("python", "backend/app/main.py", [], id="backend-source"),
            pytest.param("python", "backend/tests/conftest.py", [], id="helper"),
            pytest.param(
                "web",
                "frontend/src/lib/__tests__/new.test.ts",
                ["tests/repo", "src/lib/__tests__/new.test.ts"],
                id="web-test",
            ),
            pytest.param(
                "web", "frontend/src/main.tsx", ["tests/repo"], id="web-source"
            ),
            pytest.param(
                "web",
                "frontend/tests/repo/new.test.ts",
                ["tests/repo"],
                id="web-rule-already-in-its-directory",
            ),
        ],
    )
    def test_lists_the_edited_tests(
        self, repository: Path, group: str, path: str, expected: list[str]
    ) -> None:
        _write(repository, path)
        _git(repository, "add", ".")
        _git(repository, "commit", "-qm", "change")

        result = _run(repository, group, "--base", "HEAD^1", "--list")

        assert result.returncode == 0, result.stderr
        assert result.stdout.split() == expected

    def test_leaves_out_a_deleted_test(self, repository: Path) -> None:
        _git(repository, "rm", "-q", "backend/tests/unit/test_old.py")
        _git(repository, "commit", "-qm", "delete")

        result = _run(repository, "python", "--base", "HEAD^1", "--list")

        assert result.returncode == 0, result.stderr
        assert result.stdout.split() == []

    def test_fails_when_the_change_cannot_be_read(self, repository: Path) -> None:
        result = _run(repository, "python", "--base", "missing", "--list")

        assert result.returncode != 0


class TestRun:
    @pytest.mark.parametrize(
        ("lane", "reported"),
        [
            pytest.param(0, 0, id="passed"),
            pytest.param(1, 1, id="failed"),
            pytest.param(2, 2, id="interrupted"),
            pytest.param(5, 0, id="only-tests-of-a-longer-lane"),
        ],
    )
    def test_reports_how_the_lane_ended(
        self, repository: Path, lane: int, reported: int
    ) -> None:
        _write(repository, "backend/tests/unit/test_new.py")
        _git(repository, "add", ".")
        _git(repository, "commit", "-qm", "change")
        _runner(repository, lane)

        result = _run(repository, "python", "--base", "HEAD^1")

        assert "pr tests/unit/test_new.py -q" in result.stdout
        assert result.returncode == reported
