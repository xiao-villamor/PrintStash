"""Removing a staged file survives a failure, or a race, at any step.

``quarantine_owned_file`` moves a file aside, proves it again and deletes it. Each
system call in between can fail, and another writer can put its own file at the same
path. Both are tried here at every call instead of at the few a person would pick.
If this goes red, a hiccup of the disk either strands bytes nobody will delete or
deletes a file that belongs to someone else.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from app.modules.ingestion import staging_leases

OWNED = b"owned staging bytes"
FOREIGN = b"written by someone else"
STEPS = range(24)
_CALLS = {
    "close",
    "fstat",
    "fsync",
    "mkdir",
    "open",
    "rename",
    "rmdir",
    "stat",
    "unlink",
}


class _InterruptedOs:
    """The ``os`` module, with one action run before its *step*-th file call."""

    def __init__(self, step: int, action: Callable[[], object]) -> None:
        self._remaining = step
        self._action = action
        self.reached = False

    def __getattr__(self, name: str) -> object:
        real = getattr(os, name)
        if name not in _CALLS:
            return real

        def call(*args: object, **kwargs: object) -> object:
            if self._remaining == 0 and name != "close":
                self._remaining = -1
                self.reached = True
                self._action()
            elif self._remaining > 0:
                self._remaining -= 1
            return real(*args, **kwargs)

        return call


def _remove(path: Path, info: os.stat_result) -> bool:
    return staging_leases.quarantine_owned_file(
        path,
        receipt_id="receipt-1",
        device=info.st_dev,
        inode=info.st_ino,
        ctime_ns=info.st_ctime_ns,
        size_bytes=info.st_size,
    )


def _contents(root: Path) -> list[bytes]:
    return [entry.read_bytes() for entry in root.rglob("*") if entry.is_file()]


class TestQuarantineOwnedFile:
    @pytest.mark.parametrize("step", STEPS)
    def test_a_failed_call_never_strands_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: int
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(OWNED)
        info = path.stat()

        def fail() -> None:
            raise OSError(errno.EIO, "disk hiccup")

        with monkeypatch.context() as faulty:
            faulty.setattr(staging_leases, "os", _InterruptedOs(step, fail))
            removed = _remove(path, info)

        assert not (removed and _contents(tmp_path))
        _remove(path, info)
        assert _contents(tmp_path) == []

    @pytest.mark.parametrize("step", STEPS)
    def test_a_file_written_meanwhile_is_never_deleted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: int
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(OWNED)
        info = path.stat()
        arriving = tmp_path / "arriving"
        arriving.write_bytes(FOREIGN)

        with monkeypatch.context() as raced:
            raced.setattr(
                staging_leases,
                "os",
                _InterruptedOs(step, lambda: arriving.replace(path)),
            )
            _remove(path, info)
        _remove(path, info)

        assert FOREIGN in _contents(tmp_path)

    def test_every_call_is_interrupted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(OWNED)
        past_the_end = _InterruptedOs(STEPS.stop, lambda: None)
        monkeypatch.setattr(staging_leases, "os", past_the_end)

        assert _remove(path, path.stat())

        assert not past_the_end.reached
