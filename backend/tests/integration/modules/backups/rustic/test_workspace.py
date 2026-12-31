"""Repository credentials on disk disappear, even when their owner was killed."""

from __future__ import annotations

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
