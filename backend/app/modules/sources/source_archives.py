"""Archive files a Library source holds, listed in their folders for download.

A scan of a source whose ``archive_mode`` is ``list`` (or ``index``, which
also indexes the models inside: ``archived_models``) records each archive
file it sees (ZIP, 7z, RAR and tar, by name) as a ``SourceArchive`` and
removes the row once a completed scan no longer sees it. Nothing is opened,
extracted, hashed or copied into the Vault: a download streams the source's
current bytes after checking they still are the size (and, for a mounted
source, the modification time) the scan recorded.

Visibility follows the folder's collection, as a Model's does: a user who
can view the collection sees its archives, and archives at the library root
are visible to administrators only.
"""

from __future__ import annotations

import os
import secrets
import stat
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import batched
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Callable, Iterable, Iterator

from sqlalchemy import delete, func
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    Collection,
    CollectionRole,
    ExternalLibrary,
    ExternalLibraryArchiveMode,
    LibrarySourceKind,
    SourceArchive,
    User,
)
from app.modules.identity import rbac
from app.modules.ingestion.archive_formats import ArchiveFormat, named_format

from .library_source import LibrarySourceError, SourceEntry, source_for_library
from .root_binding import ExternalRootBindingError, assert_source_root

# A mounted archive whose mtime moved by more than this changed since the
# scan; the scan uses the same slack for linked files (FAT rounds to 2 s).
MTIME_TOLERANCE_S = 2.0
CHUNK_BYTES = 1024 * 1024
# Keys bound into one statement while recording or removing rows.
_BATCH = 500

_DIRECTORY_FLAGS = (
    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
)


def archive_format(name: str) -> ArchiveFormat | None:
    """The archive format a source file's name says it is, if any."""
    return named_format(name)


@dataclass(frozen=True)
class ArchiveSighting:
    """One archive a scan saw: where, how large, and when it last changed."""

    source_key: str
    size: int
    mtime: float | None

    @property
    def name(self) -> str:
        return PurePosixPath(self.source_key).name


def record_archives(
    session: Session,
    library: ExternalLibrary,
    sightings: Iterable[ArchiveSighting],
    *,
    scan: str,
    home: Callable[[str], Collection | None],
    remark: bool,
) -> int:
    """Add or refresh the rows for archives a scan saw, then commit.

    ``home`` maps a source key to the collection its folder files into.
    ``remark`` (remote scans) stamps every seen row with ``scan``, so the
    epoch's end can remove the rows it did not see; a mounted scan instead
    removes by its complete listing and writes only new or changed rows.
    Returns how many archives were seen.
    """
    seen = 0
    for batch in batched(sightings, _BATCH, strict=False):
        seen += len(batch)
        _record_batch(session, library, batch, scan=scan, home=home, remark=remark)
    return seen


def _record_batch(
    session: Session,
    library: ExternalLibrary,
    batch: tuple[ArchiveSighting, ...],
    *,
    scan: str,
    home: Callable[[str], Collection | None],
    remark: bool,
) -> None:
    existing = {
        row.source_key: row
        for row in session.exec(
            select(SourceArchive).where(
                SourceArchive.library_id == library.id,
                col(SourceArchive.source_key).in_([s.source_key for s in batch]),
            )
        ).all()
    }
    now = utcnow()
    for sighting in batch:
        row = existing.get(sighting.source_key)
        collection = home(sighting.source_key)
        collection_id = collection.id if collection is not None else None
        if row is None:
            session.add(
                SourceArchive(
                    library_id=int(library.id),  # type: ignore[arg-type]
                    source_key=sighting.source_key,
                    collection_id=collection_id,
                    name=sighting.name,
                    size_bytes=sighting.size,
                    source_mtime=sighting.mtime,
                    observed_scan=scan,
                )
            )
            continue
        changed = (
            row.size_bytes != sighting.size
            or row.source_mtime != sighting.mtime
            or row.collection_id != collection_id
        )
        if changed:
            row.size_bytes = sighting.size
            row.source_mtime = sighting.mtime
            row.collection_id = collection_id
            row.updated_at = now
        if changed or remark:
            row.observed_scan = scan
            session.add(row)
    session.commit()


def forget_absent(
    session: Session,
    library_id: int,
    *,
    present: set[str] | None = None,
    scan: str | None = None,
    scope: str | None = None,
) -> int:
    """Remove the rows of archives a completed scan did not see, then commit.

    A mounted scan passes its listing (``present``); a remote epoch passes the
    ``scan`` it stamped every seen row with. ``scope`` limits a folder scan
    to the keys under that folder. Returns how many rows were removed.
    """
    if (present is None) == (scan is None):
        raise ValueError("forget_absent needs exactly one of present or scan")
    statement = select(SourceArchive.id, SourceArchive.source_key).where(
        SourceArchive.library_id == library_id
    )
    if scope is not None:
        statement = statement.where(
            col(SourceArchive.source_key).startswith(scope.rstrip("/") + "/")
        )
    if scan is not None:
        statement = statement.where(SourceArchive.observed_scan != scan)
    absent = [
        archive_id
        for archive_id, key in session.exec(statement).all()
        if present is None or key not in present
    ]
    for batch in batched(absent, _BATCH, strict=False):
        session.exec(  # type: ignore[call-overload]
            delete(SourceArchive).where(col(SourceArchive.id).in_(batch))
        )
    session.commit()
    return len(absent)


def clear_library(session: Session, library_id: int) -> None:
    """Drop every listed archive of a source (it stopped listing them)."""
    session.exec(  # type: ignore[call-overload]
        delete(SourceArchive).where(SourceArchive.library_id == library_id)
    )


# -- reads -------------------------------------------------------------------


@dataclass(frozen=True)
class ListedArchive:
    archive: SourceArchive
    library_name: str
    format: ArchiveFormat

    @property
    def modified_at(self) -> datetime | None:
        mtime = self.archive.source_mtime
        return (
            None
            if mtime is None
            else datetime.fromtimestamp(mtime, tz=timezone.utc).replace(tzinfo=None)
        )


def _listed(archive: SourceArchive, library_name: str) -> ListedArchive:
    archive_kind = archive_format(archive.name)
    if archive_kind is None:
        # Scans record only names with an archive suffix.
        raise ValueError(f"source archive {archive.id} has no archive name")
    return ListedArchive(archive, library_name, archive_kind)


def _listing_scope():
    """Rows of sources that currently list archives."""
    return (
        select(SourceArchive, ExternalLibrary.name)
        .join(ExternalLibrary, ExternalLibrary.id == SourceArchive.library_id)
        .where(
            ExternalLibrary.enabled,
            col(ExternalLibrary.archive_mode).in_(
                (ExternalLibraryArchiveMode.LIST, ExternalLibraryArchiveMode.INDEX)
            ),
        )
    )


def folder_archives(
    session: Session,
    user: User,
    collection_id: int | None,
    *,
    limit: int,
    offset: int,
) -> tuple[list[ListedArchive], int]:
    """One folder's archives by name, and how many it holds in all.

    ``collection_id`` None is the library root, which only administrators
    see. A collection the user cannot view raises ``FORBIDDEN``.
    """
    if collection_id is None:
        if not user.is_superuser:
            return [], 0
        in_folder = col(SourceArchive.collection_id).is_(None)
    else:
        collection = session.get(Collection, collection_id)
        if collection is None or collection.deleted_at is not None:
            raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)
        rbac.require_collection_role(session, user, collection_id, CollectionRole.VIEW)
        in_folder = SourceArchive.collection_id == collection_id
    scope = _listing_scope().where(in_folder)
    total = session.exec(select(func.count()).select_from(scope.subquery())).one()
    rows = session.exec(
        scope.order_by(col(SourceArchive.name), col(SourceArchive.id))
        .limit(limit)
        .offset(offset)
    ).all()
    return [_listed(archive, name) for archive, name in rows], int(total)


def visible_archive(session: Session, user: User, archive_id: int) -> ListedArchive:
    """The archive ``archive_id`` if ``user`` may download it, else NOT_FOUND."""
    row = session.exec(_listing_scope().where(SourceArchive.id == archive_id)).first()
    if row is None:
        raise OperationError("source_archive_not_found", kind=ErrorKind.NOT_FOUND)
    archive, library_name = row
    # The root is administrators' only; a trashed collection grants nothing.
    allowed = rbac.role_allows(
        rbac.effective_collection_role(session, user, archive.collection_id),
        CollectionRole.VIEW,
    )
    if not allowed:
        raise OperationError("source_archive_not_found", kind=ErrorKind.NOT_FOUND)
    return _listed(archive, library_name)


# -- downloads ---------------------------------------------------------------


def _missing() -> OperationError:
    return OperationError("source_archive_missing", kind=ErrorKind.GONE)


def _changed() -> OperationError:
    return OperationError("source_archive_changed", kind=ErrorKind.CONFLICT)


@contextmanager
def open_mounted(library: ExternalLibrary, source_key: str) -> Iterator[BinaryIO]:
    """Open a regular file of a mounted source without following any link.

    Each folder is opened from the source root's descriptor with
    ``O_NOFOLLOW``, so a folder or the file swapped for a link is refused
    rather than followed out of the source. Raises ``ExternalRootBindingError``
    when the root is unusable and ``FileNotFoundError`` when the file is gone,
    renamed, or not a regular file.
    """
    assert_source_root(library)
    root = Path(library.root_path).expanduser().resolve(strict=False)
    parts = PurePosixPath(source_key).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"source key {source_key!r} is unsafe")
    try:
        directory = os.open(root, _DIRECTORY_FLAGS)
        try:
            for part in parts[:-1]:
                child = os.open(part, _DIRECTORY_FLAGS, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(
                parts[-1],
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory,
            )
        finally:
            os.close(directory)
    except OSError as exc:
        # Gone, renamed, or a folder or the file swapped for a link.
        raise FileNotFoundError(source_key) from exc
    with os.fdopen(fd, "rb") as reader:
        if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
            raise FileNotFoundError(source_key)
        yield reader


@contextmanager
def _open_mounted(
    library: ExternalLibrary, archive: SourceArchive
) -> Iterator[BinaryIO]:
    """Open a mounted archive still at the size and mtime its scan recorded."""
    with ExitStack() as stack:
        try:
            reader = stack.enter_context(open_mounted(library, archive.source_key))
        except ExternalRootBindingError as exc:
            raise OperationError(
                "library_source_unavailable", kind=ErrorKind.UNAVAILABLE
            ) from exc
        except FileNotFoundError as exc:
            raise _missing() from exc
        info = os.fstat(reader.fileno())
        if info.st_size != archive.size_bytes or (
            archive.source_mtime is not None
            and abs(info.st_mtime - archive.source_mtime) > MTIME_TOLERANCE_S
        ):
            raise _changed()
        yield reader


@contextmanager
def _open_remote(
    library: ExternalLibrary, archive: SourceArchive
) -> Iterator[BinaryIO]:
    """Fetch a remote archive to a verified temporary file and open it."""
    from app.db.session import get_session_factory
    from app.modules.storage.capacity import CapacityManager, CapacityResource

    # The temporary copy is the archive's size; refuse it on a full disk.
    claim = CapacityManager(get_session_factory()).reserve(
        f"source-archive-download:{secrets.token_hex(12)}",
        [
            CapacityResource.for_path(
                Path(tempfile.gettempdir()),
                archive.size_bytes,
                role="Source archive download",
            )
        ],
        transient=True,
    )
    try:
        source = source_for_library(library, scan_limits=False)
        with source.materialize(
            archive.source_key,
            expected=SourceEntry(archive.source_key, archive.size_bytes),
        ) as content:
            with content.path.open("rb") as reader:
                yield reader
    except LibrarySourceError as exc:
        if str(exc) == "library_source_missing":
            raise _missing() from exc
        if str(exc) in {"library_source_changed", "library_source_size_mismatch"}:
            raise _changed() from exc
        raise OperationError(
            "library_source_unavailable", kind=ErrorKind.UNAVAILABLE
        ) from exc
    finally:
        claim.release()


@contextmanager
def open_archive(session: Session, archive: SourceArchive) -> Iterator[BinaryIO]:
    """A reader over the archive's current bytes, checked against its row."""
    library = session.get(ExternalLibrary, archive.library_id)
    if library is None:
        raise OperationError("source_archive_not_found", kind=ErrorKind.NOT_FOUND)
    opener = (
        _open_mounted
        if library.source_kind == LibrarySourceKind.MOUNTED
        else _open_remote
    )
    with opener(library, archive) as reader:
        yield reader


def read_exactly(reader: BinaryIO, size: int) -> Iterator[bytes]:
    """Yield ``size`` bytes, raising if the file ends early or runs long."""
    remaining = size
    while remaining:
        chunk = reader.read(min(CHUNK_BYTES, remaining))
        if not chunk:
            raise _changed()
        remaining -= len(chunk)
        yield chunk
    if reader.read(1):
        raise _changed()
