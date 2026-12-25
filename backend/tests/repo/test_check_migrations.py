"""Merged Alembic revisions must survive unchanged in the committed tree."""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR

SCRIPT = BACKEND_DIR / "scripts/check_migrations.py"
REVISION = Path("backend/alembic/versions/001 old.py")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "fixture")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init")
    revision = tmp_path / REVISION
    revision.parent.mkdir(parents=True)
    revision.write_text("original")
    _commit(tmp_path)
    return tmp_path


def _check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        cwd=repo / "backend",
        capture_output=True,
        text=True,
    )


def _change_revision(repo: Path, change: str) -> None:
    revision = repo / REVISION
    match change:
        case "edit":
            revision.write_text("edited")
        case "remove":
            revision.unlink()
        case "rename":
            revision.rename(revision.with_name("002 new.py"))
        case "move":
            revision.rename(repo / "outside.py")
        case "replace":
            revision.unlink()
            revision.symlink_to("original")


class TestMigrationHistory:
    @pytest.mark.parametrize("change", ["edit", "remove", "rename", "move", "replace"])
    def test_rejects_revision_change(self, repo: Path, change: str) -> None:
        _change_revision(repo, change)
        _commit(repo)

        result = _check(repo, "--base", "HEAD^1")

        assert result.returncode == 1, result.stderr
        assert REVISION.as_posix() in result.stderr
        assert "new revision" in result.stderr

    def test_allows_new_revision(self, repo: Path) -> None:
        (repo / REVISION).with_name("002 new.py").write_text("new")
        _commit(repo)

        result = _check(repo, "--base", "HEAD^1")

        assert result.returncode == 0, result.stderr

    def test_ignores_unrelated_changes(self, repo: Path) -> None:
        (repo / "backend/alembic/env.py").write_text("unrelated")
        _commit(repo)
        (repo / REVISION).write_text("uncommitted")
        _git(repo, "add", "-A")

        result = _check(repo, "--base", "HEAD^1")

        assert result.returncode == 0, result.stderr

    def test_requires_base(self, repo: Path) -> None:
        result = _check(repo)

        assert result.returncode == 2
        assert "--base" in result.stderr

    @pytest.mark.parametrize("base", ["unknown", "HEAD^{tree}", "--help", ""])
    def test_rejects_invalid_base(self, repo: Path, base: str) -> None:
        result = _check(repo, f"--base={base}")

        assert result.returncode == 2
        assert f"Cannot resolve --base {base!r}" in result.stderr

    def test_reports_shallow_history(self, repo: Path) -> None:
        (repo / REVISION).write_text("edited")
        _commit(repo)
        shallow = repo / "shallow"
        _git(repo, "clone", "--depth=1", repo.as_uri(), str(shallow))

        result = _check(shallow, "--base", "HEAD^1")

        assert result.returncode == 2
        assert "HEAD^1" in result.stderr
        assert "fetch" in result.stderr

    def test_reports_each_path(self, repo: Path) -> None:
        second = REVISION.with_name("002\nother.py")
        (repo / second).write_text("second")
        _commit(repo)
        (repo / REVISION).unlink()
        (repo / second).unlink()
        _commit(repo)

        result = _check(repo, "--base", "HEAD^1")

        assert result.returncode == 1
        assert repr(REVISION.as_posix()) in result.stderr
        assert repr(second.as_posix()) in result.stderr

    def test_reports_missing_head(self, repo: Path) -> None:
        _git(repo, "tag", "base")
        _git(repo, "checkout", "--orphan", "unborn")

        result = _check(repo, "--base", "base")

        assert result.returncode == 2
        assert "Cannot compare --base 'base' with HEAD" in result.stderr
