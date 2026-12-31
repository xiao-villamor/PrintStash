"""One ZIP reader scoped to a selection Job, with at most one future member."""

from __future__ import annotations

import errno
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import replace
from pathlib import Path
from threading import Event

from printstash_core.files import ArchiveEntry

from app.core.cancellation import cancellation_scope, checkpoint
from app.core.errors import ErrorKind, OperationError

from .batch_contracts import StagedArchiveEntry
from .scratch_windows import ScratchWindow


def _reservation_size(entry: ArchiveEntry) -> int:
    # Even an empty member requires a positive scratch reservation.
    return max(1, entry.size_bytes)


def _wait_for_read(task: Future[StagedArchiveEntry]) -> None:
    while not wait((task,), timeout=0.25).done:
        checkpoint()


def read_ahead(
    entries: tuple[ArchiveEntry, ...],
    *,
    create: Callable[[int], ScratchWindow],
    expand: Callable[[ArchiveEntry, Path], StagedArchiveEntry],
    byte_limit: int,
) -> Generator[tuple[ArchiveEntry, ScratchWindow, StagedArchiveEntry], None, None]:
    """The Job owns every admission, receipt, cancellation probe and commit.

    Only the reader touches the ZIP after discovery. Its output has no
    authority to publish. Join it before the caller closes either window or
    the archive, including on early close while the next file is syncing.
    """
    stop = Event()

    def read(entry: ArchiveEntry, directory: Path) -> StagedArchiveEntry:
        with cancellation_scope(stop.is_set):
            return expand(entry, directory)

    current: ScratchWindow | None = None
    spare: ScratchWindow | None = None
    future: Future[StagedArchiveEntry] | None = None
    disabled = False
    failure: Exception | None = None

    with ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="archive-reader"
    ) as reader:

        def prepare(position: int) -> None:
            nonlocal spare, future, disabled, failure
            # A member can be consumed without publication. A retained hook
            # must never fill a later slot with that member's successor.
            if stop.is_set() or position != index:
                raise RuntimeError("archive_entry_expired")
            entry = entries[position + 1]
            if future is not None or disabled:
                return
            checkpoint(force=True)
            size = _reservation_size(entry)
            try:
                if spare is None:
                    spare = create(size)
                else:
                    spare.admit(size)
                future = reader.submit(read, entry, spare.directory)
            except Exception as exc:
                # The current publication owns its space. A failed lookahead
                # is handled in the following turn, never charged to this one.
                if (
                    isinstance(exc, OperationError) and exc.kind is ErrorKind.CAPACITY
                ) or (isinstance(exc, OSError) and exc.errno == errno.ENOSPC):
                    disabled = True
                else:
                    failure = exc

        try:
            for index, entry in enumerate(entries):
                checkpoint(force=True)
                if failure is not None:
                    raise failure
                prefetched = future is not None
                if future is None:
                    size = _reservation_size(entry)
                    if current is None:
                        current = create(size)
                    else:
                        current.admit(size)
                    future = reader.submit(read, entry, current.directory)
                assert current is not None
                _wait_for_read(future)
                try:
                    output = future.result()
                except OSError as exc:
                    if not prefetched or exc.errno != errno.ENOSPC:
                        raise
                    assert spare is not None
                    checkpoint(force=True)
                    # The prior yield released its bytes and credit durably.
                    # Retire the joined reader's failed window before admitting
                    # the same member in the now empty prior window.
                    current.close()
                    current, spare = spare, None
                    disabled = True
                    checkpoint(force=True)
                    current.admit(_reservation_size(entry))
                    future = reader.submit(read, entry, current.directory)
                    _wait_for_read(future)
                    output = future.result()
                future = None
                if index + 1 < len(entries) and not disabled:
                    following = entries[index + 1]
                    if (
                        _reservation_size(following) + _reservation_size(entry)
                        <= byte_limit
                    ):
                        output = replace(
                            output, on_reserved=lambda position=index: prepare(position)
                        )
                yield entry, current, output
                if future is not None:
                    current, spare = spare, current
        finally:
            stop.set()
