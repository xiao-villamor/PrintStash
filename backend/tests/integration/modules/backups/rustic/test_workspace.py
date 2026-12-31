"""Repository credentials on disk disappear, even when their owner was killed."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from app.modules.backups.rustic import workspace


@pytest.fixture
def temporary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


class TestPrivateWorkspace:
    def test_restricts_credentials_to_their_owner(self, temporary: Path) -> None:
        with workspace.private_workspace() as private:
            workspace.write_private(private / "source.toml", "secret")

            assert private.stat().st_mode & 0o777 == 0o700
            assert (private / "source.toml").stat().st_mode & 0o777 == 0o600

    def test_removes_credentials_after_a_failure(self, temporary: Path) -> None:
        with pytest.raises(LookupError), workspace.private_workspace() as private:
            workspace.write_private(private / "source.toml", "secret")
            raise LookupError

        assert list(temporary.iterdir()) == []

    def test_removes_an_abandoned_workspace(self, temporary: Path) -> None:
        abandoned = temporary / f"{workspace.PREFIX}crashed"
        abandoned.mkdir()
        (abandoned / "source.toml").write_text("secret")

        with workspace.private_workspace():
            assert not abandoned.exists()

    def test_keeps_a_workspace_in_use(self, temporary: Path) -> None:
        with workspace.private_workspace() as first:
            workspace.write_private(first / "source.toml", "secret")

            with workspace.private_workspace():
                assert (first / "source.toml").read_text() == "secret"

    def test_leaves_foreign_entries_alone(self, temporary: Path) -> None:
        foreign = temporary / f"{workspace.PREFIX}notes"
        foreign.write_text("a file, not a workspace")

        with workspace.private_workspace():
            assert foreign.read_text() == "a file, not a workspace"

    def test_reports_an_unusable_temporary_folder(
        self, temporary: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "tempdir", str(temporary / "gone"))

        with (
            pytest.raises(workspace.WorkspaceUnavailable),
            workspace.private_workspace(),
        ):
            pytest.fail("no workspace can exist here")

    def test_leaves_the_workspace_of_another_account_alone(
        self, temporary: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        theirs = temporary / f"{workspace.PREFIX}theirs"
        theirs.mkdir()
        monkeypatch.setattr(os, "geteuid", lambda: theirs.stat().st_uid + 1)

        with workspace.private_workspace():
            assert theirs.is_dir()

    def test_starts_again_when_a_cleaner_takes_the_new_folder(
        self, temporary: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        make = tempfile.mkdtemp
        made: list[str] = []

        def taken_once(**options: str) -> str:
            path = make(**options)
            made.append(path)
            if len(made) == 1:
                Path(path).rmdir()
            return path

        monkeypatch.setattr(tempfile, "mkdtemp", taken_once)

        with workspace.private_workspace() as private:
            assert (len(made), str(private)) == (2, made[1])
            assert private.is_dir()

    def test_starts_again_when_the_folder_goes_while_it_is_claimed(
        self, temporary: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lock = workspace.fcntl.flock
        claimed: list[Path] = []

        def taken_once(descriptor: int, operation: int) -> None:
            if not claimed:
                [folder] = temporary.iterdir()
                claimed.append(folder)
                folder.rmdir()
            lock(descriptor, operation)

        monkeypatch.setattr(workspace.fcntl, "flock", taken_once)

        with workspace.private_workspace() as private:
            assert private.is_dir()
            assert private != claimed[0]


class TestWritePrivate:
    def test_never_writes_over_an_existing_file(self, tmp_path: Path) -> None:
        workspace.write_private(tmp_path / "source.toml", "first")

        with pytest.raises(workspace.WorkspaceUnavailable):
            workspace.write_private(tmp_path / "source.toml", "second")

        assert (tmp_path / "source.toml").read_text() == "first"
