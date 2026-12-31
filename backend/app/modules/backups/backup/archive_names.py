"""How a backup archive's file name is written and recognised.

Every destination keeps the name, so it is the one thing a listing can read
without opening the archive. The id at its end routes a request to a backup; it
proves nothing about the bytes.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

ARCHIVE_SUFFIX = ".tar.gz"

_PREFIX = "printstash-backup-"

_LEGACY_PREFIX = "nexus3d-backup-"


def new_archive_name(backup_id: str, created_at: datetime) -> str:
    """Name a new archive after its date and id."""
    return (
        f"{_PREFIX}{created_at.strftime('%Y%m%d-%H%M%S')}-{backup_id}{ARCHIVE_SUFFIX}"
    )


def has_archive_prefix(name: str) -> bool:
    """Whether this product, under either of its names, starts archives like this."""
    return name.startswith((_PREFIX, _LEGACY_PREFIX))


def is_archive_name(name: str) -> bool:
    return has_archive_prefix(name) and name.endswith(ARCHIVE_SUFFIX)


def backup_id_from_archive_name(name: str) -> str:
    """Read the id, or refuse a name that has none."""
    if not name.endswith(ARCHIVE_SUFFIX):
        raise ValueError("backup_key_invalid")
    stem = name.removesuffix(ARCHIVE_SUFFIX)
    backup_id = stem.rsplit("-", 1)[-1]
    if not backup_id:
        raise ValueError("backup_key_invalid")
    return backup_id


def archives_in(directory: Path) -> list[Path]:
    """The files of a directory that are named like archives, newest first."""
    return sorted(
        [
            *directory.glob(f"{_PREFIX}*{ARCHIVE_SUFFIX}"),
            *directory.glob(f"{_LEGACY_PREFIX}*{ARCHIVE_SUFFIX}"),
        ],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
