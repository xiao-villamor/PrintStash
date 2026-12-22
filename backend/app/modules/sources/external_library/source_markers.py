"""Whether an indexed file still matches what its source lists.

A scan reads a file's bytes only when a listing gives it a reason to. The same
rule serves mounted folders, which list a size and a time, and remote sources,
which may also list an ETag and a version.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.core.time import ensure_utc
from app.db.models import File

from ..source_archives import MTIME_TOLERANCE_S

HASH_MAX_AGE = timedelta(days=7)
"""How long unchanged markers are believed before the bytes are read again."""


@dataclass(frozen=True)
class SourceMarkers:
    """What a listing says about a file's bytes."""

    size: int
    mtime: float | None
    etag: str | None = None
    version_id: str | None = None

    def match(self, file_row: File) -> bool:
        """Whether every marker the source offers equals the recorded one.

        A listing with no usable marker proves nothing, so it never matches.
        Filesystems round times (FAT to two seconds, SMB and floats too), so a
        time within the tolerance is the same time; an edit inside it changes
        the size or is caught when the hash is due. An S3 version of ``null``
        names an unversioned object and proves nothing either.
        """
        if file_row.size_bytes != self.size:
            return False
        usable = False
        if self.mtime is not None:
            usable = True
            if (
                file_row.source_mtime is None
                or abs(file_row.source_mtime - self.mtime) > MTIME_TOLERANCE_S
            ):
                return False
        if self.etag:
            usable = True
            if self.etag != file_row.source_etag:
                return False
        if self.version_id and self.version_id != "null":
            usable = True
            if self.version_id != file_row.source_version_id:
                return False
        return usable


def hash_due(file_row: File, now: datetime) -> bool:
    """Whether the bytes were last read too long ago to trust the markers."""
    verified_at = file_row.source_verified_at
    return verified_at is None or ensure_utc(verified_at) <= now - HASH_MAX_AGE


def is_current(file_row: File, markers: SourceMarkers, now: datetime) -> bool:
    """Whether a scan may skip an indexed file without reading it."""
    return markers.match(file_row) and not hash_due(file_row, now)
