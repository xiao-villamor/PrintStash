"""Private, short-lived files that hand credentials to one command."""

import fcntl
import os
import shutil
import tempfile
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path

PREFIX = "printstash-rustic-"


class WorkspaceUnavailable(Exception):
    """The host has no room or permission for private files."""


@contextmanager
def private_workspace() -> Generator[Path]:
    """Yield an owner-only directory that a later workspace removes after a crash."""
    try:
        remove_abandoned()
        path, lock = _claim()
    except OSError as error:
        raise WorkspaceUnavailable from error
    try:
        yield path
    finally:
        try:
            shutil.rmtree(path)
        finally:
            os.close(lock)


def write_private(path: Path, content: str) -> None:
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
    except OSError as error:
        raise WorkspaceUnavailable from error


def remove_abandoned() -> None:
    """Delete the directories whose owner died before removing its credentials."""
    for path in Path(tempfile.gettempdir()).glob(f"{PREFIX}*"):
        with suppress(BlockingIOError, FileNotFoundError, NotADirectoryError):
            if path.lstat().st_uid != os.geteuid():
                continue
            lock = _open_directory(path)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(path)
            finally:
                os.close(lock)


def _claim() -> tuple[Path, int]:
    while True:
        path = Path(tempfile.mkdtemp(prefix=PREFIX))
        try:
            lock = _open_directory(path)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if path.exists():
                return path, lock
        except BaseException:
            os.close(lock)
            raise
        os.close(lock)


def _open_directory(path: Path) -> int:
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
