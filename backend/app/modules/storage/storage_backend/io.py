"""Crash-safe local stream publication and directory synchronization."""

from __future__ import annotations

import io
import os
import stat as stat_module
import tempfile
from pathlib import Path
from typing import IO, BinaryIO, TypeGuard

from printstash_core.files import publish_staged_file

from app.core.cancellation import checkpoint
from app.core.logging import get_logger

from .contracts import ByteSource, StorageCollisionError

logger = get_logger(__name__)


def is_file_object(src: ByteSource) -> TypeGuard[IO[bytes]]:
    """Whether *src* is a file object rather than a bare source of bytes."""
    return hasattr(src, "tell") and hasattr(src, "fileno")


def file_backed_size(src: IO[bytes]) -> int | None:
    """Bytes left in *src* when it reads a regular file, which needs no spool.

    A file is already seekable and its size is known, which is everything the
    spool exists to provide. Copying a staged file into a spool first would
    write it to disk a second time before uploading it.
    """
    try:
        position = src.tell()
        info = os.fstat(src.fileno())
    except AttributeError, OSError, io.UnsupportedOperation:
        return None
    if not stat_module.S_ISREG(info.st_mode):
        return None
    return max(0, info.st_size - position)


def fsync_directory(path: Path) -> None:
    """Persist directory-entry changes after create/rename/unlink."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _copy_stream_create_only(src: BinaryIO, dest: Path) -> Path:
    """Fully stage and sync a stream, then publish *dest* without replacement.

    Hardlinkless destinations use an exclusive copy; consume only after return.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".printstash-download-", dir=dest.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as destination:
            while True:
                checkpoint()
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                destination.write(chunk)
            destination.flush()
            os.fsync(destination.fileno())
        checkpoint(force=True)
        try:
            publish_staged_file(temp, dest)
        except FileExistsError as exc:
            raise StorageCollisionError(str(dest)) from exc
        fsync_directory(dest.parent)
        return dest
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "storage download temp cleanup failed", extra={"path": str(temp)}
            )
