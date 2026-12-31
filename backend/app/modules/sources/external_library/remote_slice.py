"""How much of a remote source one Job takes on before it hands over.

A remote listing can be larger than any Job should hold. A slice is bounded by
objects, bytes and time; what is left waits for the next one, which resumes at
the last committed object.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic

from app.db.models import SUFFIX_TO_FILE_TYPE

from .. import source_archives
from ..library_source import LibrarySourceError, SourceEntry, SourcePage

PAGE_LIMIT = 1000
SLICE_MAX_BYTES = 2 * 1024 * 1024 * 1024
SLICE_MAX_SECONDS = 15 * 60
DEADLINE_ERROR = "remote_scan_slice_deadline"


class SliceDeadline:
    """The wall-clock end of one slice.

    A blocking provider or parser call cannot be interrupted safely, so the
    deadline is checked between objects: a slow source cannot turn one scan
    into an unbounded network job.
    """

    def __init__(self) -> None:
        self._started = monotonic()

    @property
    def at(self) -> float:
        return self._started + SLICE_MAX_SECONDS

    def check(self) -> None:
        if monotonic() - self._started >= SLICE_MAX_SECONDS:
            raise LibrarySourceError(DEADLINE_ERROR)


@dataclass(frozen=True)
class RemoteSlice:
    """The part of a listed page this slice processes.

    ``page`` ends where the slice does. ``seen`` are its entries, and
    ``to_read`` the files and archives among them that may need their bytes.
    """

    page: SourcePage
    listed_keys: frozenset[str]
    seen: tuple[SourceEntry, ...]
    to_read: tuple[SourceEntry, ...]
    bytes_to_read: int

    @property
    def cursors(self) -> dict[str, str]:
        """Where to resume after each object, by key."""
        return dict(
            zip(
                (entry.key for entry in self.page.entries),
                self.page.entry_cursors,
                strict=False,
            )
        )

    @property
    def archives(self) -> Iterator[SourceEntry]:
        return (entry for entry in self.seen if is_archive(entry))

    @property
    def oversized_archives(self) -> Iterator[SourceEntry]:
        """Archives larger than a whole slice, refused without reading."""
        return (entry for entry in self.archives if entry.size > SLICE_MAX_BYTES)


def is_archive(entry: SourceEntry) -> bool:
    return source_archives.archive_format(entry.key) is not None


def _may_be_read(entry: SourceEntry, *, indexing: bool) -> bool:
    if Path(entry.key).suffix.lower() in SUFFIX_TO_FILE_TYPE:
        return True
    return indexing and is_archive(entry) and entry.size <= SLICE_MAX_BYTES


def take_slice(page: SourcePage, *, indexing: bool) -> RemoteSlice:
    """Take entries in order until the next one would exceed the byte limit.

    A page that cannot resume part way must fit whole, and its first object
    must fit on its own: otherwise no later slice could get past it.
    """
    to_read: list[SourceEntry] = []
    bytes_to_read = 0
    consumed = 0
    taken = page
    for index, entry in enumerate(page.entries):
        readable = _may_be_read(entry, indexing=indexing)
        if readable and bytes_to_read + entry.size > SLICE_MAX_BYTES:
            if not page.entry_cursors or consumed == 0:
                raise LibrarySourceError("remote_scan_slice_byte_limit")
            taken = replace(
                page, next_cursor=page.entry_cursors[consumed - 1], complete=False
            )
            break
        consumed = index + 1
        if readable:
            to_read.append(entry)
            bytes_to_read += entry.size
    return RemoteSlice(
        page=taken,
        listed_keys=frozenset(entry.key for entry in page.entries),
        seen=page.entries[:consumed],
        to_read=tuple(to_read),
        bytes_to_read=bytes_to_read,
    )
