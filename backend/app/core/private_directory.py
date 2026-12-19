"""Directories that only the PrintStash process user may enter.

Staging quarantine, scratch windows and the compute broker root hold bytes or
a socket that another local account must not reach. Each creates its
directory with ``mkdir(path, 0o700)``, but the requested mode is not what the
filesystem guarantees: on a ZFS dataset with an inheriting NFSv4 ACL (TrueNAS
SCALE, ``aclmode=passthrough``) an inherited ``group@`` entry yields 0770
(#836). A umask only removes bits, so it cannot explain or repair that.

The directory is therefore opened without following a symlink and, when its
mode is not 0700, restricted through the open descriptor and checked again.
``chmod`` under ``aclmode=passthrough`` rewrites the ``owner@``, ``group@``
and ``everyone@`` entries to match. A dataset that rejects it
(``aclmode=restricted``) or keeps reporting another mode is refused, with
the path and mode logged for the operator.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

PRIVATE_MODE = 0o700
_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)

_logger = logging.getLogger(__name__)


class PrivateDirectoryError(Exception):
    """The directory is absent, not a real directory, or not owner-only."""


def open_private_directory(
    path: str | Path, *, dir_fd: int | None = None, owner_uid: int | None = None
) -> int:
    """Open an existing directory restricted to mode 0700 and return its FD.

    ``path`` is resolved relative to ``dir_fd`` when one is given. With
    ``owner_uid``, a directory owned by another account is refused before its
    mode is touched. The caller owns the returned descriptor; every refusal
    closes it first.
    """
    try:
        fd = os.open(path, _FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise PrivateDirectoryError(f"private directory unavailable: {path}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            raise PrivateDirectoryError(f"private directory is not a directory: {path}")
        if owner_uid is not None and info.st_uid != owner_uid:
            raise PrivateDirectoryError(f"private directory has another owner: {path}")
        mode = stat.S_IMODE(info.st_mode)
        if mode == PRIVATE_MODE:
            return fd
        try:
            os.fchmod(fd, PRIVATE_MODE)
            restricted = stat.S_IMODE(os.fstat(fd).st_mode)
        except OSError as exc:
            _logger.warning(
                "private directory %s has mode %s and chmod 0700 failed: %s",
                _describe(path, dir_fd),
                oct(mode),
                exc.strerror or type(exc).__name__,
            )
            raise PrivateDirectoryError(
                f"private directory not private: {path}"
            ) from exc
        if restricted != PRIVATE_MODE:
            _logger.warning(
                "private directory %s has mode %s and still reports %s after chmod 0700",
                _describe(path, dir_fd),
                oct(mode),
                oct(restricted),
            )
            raise PrivateDirectoryError(f"private directory not private: {path}")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _describe(path: str | Path, dir_fd: int | None) -> str:
    """Name the directory for an operator, including its parent when known."""
    if dir_fd is None:
        return str(path)
    try:
        return os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), path)
    except OSError:
        return str(path)
