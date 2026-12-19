"""PrintStash's private working directories stay owner-only on ACL datasets.

Staging quarantine, scratch windows and the compute broker keep bytes or
sockets that only the PrintStash process may reach, so each one refuses a
directory other users could enter. On a TrueNAS dataset with an inheriting
NFSv4 ACL, `mkdir(path, 0o700)` produces 0770 (#836). Those directories are
restricted with chmod instead of refused; one that cannot be made private, is
not a directory or is reached through a symlink is still refused.
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

import pytest

from app.core.private_directory import PrivateDirectoryError, open_private_directory


def _mode(fd: int) -> int:
    return stat.S_IMODE(os.fstat(fd).st_mode)


class TestRestriction:
    @pytest.mark.parametrize("inherited", [0o770, 0o755, 0o2770, 0o700])
    def test_opens_the_directory_owner_only(self, tmp_path: Path, inherited: int):
        directory = tmp_path / "private"
        directory.mkdir()
        directory.chmod(inherited)

        fd = open_private_directory(directory)
        try:
            assert _mode(fd) == 0o700
            assert os.path.samestat(os.fstat(fd), directory.stat())
        finally:
            os.close(fd)

    def test_opens_a_name_relative_to_its_parent(self, tmp_path: Path):
        (tmp_path / "private").mkdir()
        (tmp_path / "private").chmod(0o770)
        parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fd = open_private_directory("private", dir_fd=parent)
        finally:
            os.close(parent)
        try:
            assert _mode(fd) == 0o700
            assert os.path.samestat(os.fstat(fd), (tmp_path / "private").stat())
        finally:
            os.close(fd)

    def test_leaves_a_private_directory_untouched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        directory = tmp_path / "private"
        directory.mkdir(mode=0o700)
        calls: list[int] = []
        monkeypatch.setattr(os, "fchmod", lambda fd, mode: calls.append(mode))

        os.close(open_private_directory(directory))

        assert calls == []


class TestRefusal:
    def test_refuses_when_the_dataset_rejects_chmod(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ):
        # aclmode=restricted rejects chmod on a path that carries an ACL.
        directory = tmp_path / "private"
        directory.mkdir()
        directory.chmod(0o770)

        def refuse(fd: int, mode: int) -> None:
            raise PermissionError(errno.EPERM, "chmod refused")

        monkeypatch.setattr(os, "fchmod", refuse)

        with pytest.raises(PrivateDirectoryError), caplog.at_level("WARNING"):
            open_private_directory(directory)
        assert directory.stat().st_mode & 0o777 == 0o770
        assert "mode 0o770" in caplog.text and str(directory) in caplog.text

    def test_refuses_when_chmod_leaves_group_access(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        # A filesystem can accept chmod and keep reporting the ACL's mode.
        directory = tmp_path / "private"
        directory.mkdir()
        directory.chmod(0o770)
        monkeypatch.setattr(os, "fchmod", lambda fd, mode: None)

        with pytest.raises(PrivateDirectoryError):
            open_private_directory(directory)

    def test_refuses_another_owner_without_changing_its_mode(self, tmp_path: Path):
        directory = tmp_path / "private"
        directory.mkdir()
        directory.chmod(0o770)

        with pytest.raises(PrivateDirectoryError):
            open_private_directory(directory, owner_uid=os.getuid() + 1)
        assert directory.stat().st_mode & 0o777 == 0o770

    @pytest.mark.parametrize("kind", ["symlink", "file", "missing"])
    def test_refuses_what_is_not_a_directory_of_its_own(
        self, tmp_path: Path, kind: str
    ):
        target = tmp_path / "foreign"
        target.mkdir()
        target.chmod(0o770)  # mkdir's mode is reduced by the umask.
        candidate = tmp_path / "private"
        if kind == "symlink":
            candidate.symlink_to(target, target_is_directory=True)
        elif kind == "file":
            candidate.write_bytes(b"not a directory")

        with pytest.raises(PrivateDirectoryError):
            open_private_directory(candidate)
        assert target.stat().st_mode & 0o777 == 0o770
