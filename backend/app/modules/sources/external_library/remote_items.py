"""Indexing one remote file or archive from a verified temporary copy."""

from __future__ import annotations

from collections.abc import Callable, Collection
from pathlib import Path

from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    ArchiveSkipReason,
    ExternalLibrary,
    ExternalLibraryTombstone,
    File,
    SourceArchive,
)
from app.db.scopes import live
from app.modules.ingestion.archive_walk import RefusedArchive
from app.modules.ingestion.ingestion import (
    ArtifactCommand,
    ExternalIndexed,
    SourceDesign,
    persist_artifact,
)
from app.modules.storage.hashing import sha256_file

from .. import archived_models
from ..library_source import LibrarySource, SourceEntry
from ..library_source import timestamp as source_timestamp
from ..linked_files import follow_moved_models, move_linked_file
from .folder_homes import remote_archive_home, remote_collection
from .indexing import model_for, reindex_changed
from .remote_epoch import RemoteEpoch


def remote_uri(library: ExternalLibrary, key: str) -> str:
    return f"source://{library.connection_id}/{key.lstrip('/')}"


def index_remote_file(
    session: Session,
    library: ExternalLibrary,
    source: LibrarySource,
    entry: SourceEntry,
    *,
    moved_from: Callable[[str], File | None],
) -> tuple[File, bool]:
    """Index a new remote key, or recognise it as an indexed file that moved.

    ``moved_from(digest)`` returns the indexed row these bytes used to be at,
    if any; that row then follows the key instead of a new File being made.
    Returns the row and whether it moved.
    """
    library_id = library.id
    if library_id is None:
        raise ValueError("external library is not stored")
    name = Path(entry.key)
    with source.materialize(entry.key, expected=entry) as content:
        digest = sha256_file(content.path)
        previous = moved_from(digest)
        if previous is not None:
            _follow_key(session, library, previous, content.entry, entry.key)
            return previous, True
        row = persist_artifact(
            session,
            ArtifactCommand(
                model=model_for(
                    session,
                    blob_hash=digest,
                    name=name.stem,
                    home=lambda: remote_collection(session, library, entry.key),
                ),
                staged_path=content.path,
                original_filename=name.name,
                file_type=SUFFIX_TO_FILE_TYPE[name.suffix.lower()],
                blob_hash=digest,
                design=SourceDesign(digest),
                destination=ExternalIndexed(
                    remote_uri(library, entry.key),
                    library_id,
                    source_key=entry.key,
                    verified_at=utcnow(),
                    source_mtime=source_timestamp(content.entry.modified_at),
                    source_etag=content.entry.etag,
                    source_version_id=content.entry.version_id,
                ),
            ),
        )
        return row, False


def _follow_key(
    session: Session,
    library: ExternalLibrary,
    file_row: File,
    read: SourceEntry,
    key: str,
) -> None:
    """Point a moved row at its new key, with the markers of the verified read."""
    move_linked_file(
        session,
        file_row,
        path=remote_uri(library, key),
        source_key=key,
        source_mtime=source_timestamp(read.modified_at),
    )
    file_row.source_etag = read.etag
    file_row.source_version_id = read.version_id
    session.add(file_row)
    session.commit()
    follow_moved_models(
        session,
        library,
        {file_row.model_id},
        lambda moved: remote_collection(session, library, moved),
    )


def reindex_remote_file(
    session: Session,
    file_row: File,
    source: LibrarySource,
    entry: SourceEntry,
) -> bool:
    """Re-read an indexed key. Returns whether its bytes changed."""
    with source.materialize(entry.key, expected=entry) as content:
        changed = reindex_changed(
            session,
            file_row,
            content.path,
            content.entry.size,
            source_timestamp(content.entry.modified_at),
        )
        file_row.source_etag = content.entry.etag
        file_row.source_version_id = content.entry.version_id
        session.add(file_row)
        session.commit()
        return changed


def remote_placement(
    session: Session, library: ExternalLibrary
) -> archived_models.ArchivePlacement:
    """How a remote source names and files the models inside its archives."""

    def tombstoned(key: str) -> bool:
        return (
            session.exec(
                select(ExternalLibraryTombstone.id).where(
                    ExternalLibraryTombstone.library_id == library.id,
                    ExternalLibraryTombstone.source_key == key,
                    col(ExternalLibraryTombstone.cleared_at).is_(None),
                )
            ).first()
            is not None
        )

    def taken(key: str) -> bool:
        return (
            session.exec(
                select(File.id).where(
                    File.external_library_id == library.id,
                    File.source_key == key,
                    live(File),
                    ~archived_models.is_archived(),
                )
            ).first()
            is not None
        )

    return archived_models.ArchivePlacement(
        uri=lambda key: remote_uri(library, key),
        home=remote_archive_home(session, library),
        tombstoned=tombstoned,
        taken=taken,
    )


def _signature(entry: SourceEntry) -> archived_models.ArchiveSignature:
    return archived_models.ArchiveSignature(
        entry.size, source_timestamp(entry.modified_at), entry.etag
    )


def refuse_oversized_archive(
    session: Session,
    library: ExternalLibrary,
    entry: SourceEntry,
    placement: archived_models.ArchivePlacement,
    outcome: archived_models.ArchiveOutcome,
) -> None:
    """Record an archive no slice can hold as skipped, without reading it."""
    archived_models.apply_reading(
        session,
        library,
        entry.key,
        _signature(entry),
        RefusedArchive(ArchiveSkipReason.TOO_LARGE),
        placement,
        outcome,
    )


def index_remote_archive(
    epoch: RemoteEpoch,
    library: ExternalLibrary,
    source: LibrarySource,
    entry: SourceEntry,
    listed_keys: Collection[str],
    placement: archived_models.ArchivePlacement,
    outcome: archived_models.ArchiveOutcome,
) -> None:
    """Index one remote archive's models unless they are at its signature.

    A new archive holding exactly what an indexed one not seen this epoch
    held is that archive moved (the same rule, and caveat, as a moved file:
    see :meth:`RemoteEpoch.move_origin`).
    """
    session, library_id = epoch.session, epoch.library_id
    signature = _signature(entry)
    row = session.exec(
        select(SourceArchive).where(
            SourceArchive.library_id == library_id,
            SourceArchive.source_key == entry.key,
        )
    ).first()
    if archived_models.indexed_at(row, signature):
        return
    with source.materialize(entry.key, expected=entry) as content:
        reading = archived_models.read_archive(content.path, entry.key)
    indexed = archived_models.indexed_archives(session, library_id)
    if entry.key not in indexed:
        present = epoch.seen_archives() | set(listed_keys)
        origin = archived_models.find_move(
            entry.key,
            signature,
            reading,
            {key: archive for key, archive in indexed.items() if key not in present},
        )
        if origin is not None:
            outcome.moved += archived_models.move_archive(
                session, library, origin, entry.key, indexed[origin], placement
            )
    archived_models.apply_reading(
        session, library, entry.key, signature, reading, placement, outcome
    )
