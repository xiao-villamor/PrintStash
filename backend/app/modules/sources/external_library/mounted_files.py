"""Indexing a mounted folder's files in place, and following the ones that move."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    Collection,
    ExternalLibrary,
    ExternalLibraryCollectionMode,
    File,
    FileRevisionStatus,
    FileType,
)
from app.db.transactions import begin_write
from app.modules.ingestion.ingestion import (
    ArtifactCommand,
    ExternalIndexed,
    Revision,
    SourceDesign,
    persist_artifact,
)
from app.modules.library.source_tombstones import prepare_trial_move
from app.modules.storage.hashing import sha256_file, sha256_stream

from ..linked_files import follow_moved_models, move_linked_file
from ..root_binding import ExternalRootBindingError
from .folder_homes import ScanHomes, collection_path_for, mounted_collection
from .indexed_files import IndexedFile
from .indexing import model_for
from .pinned_tree import PinnedFile, PinnedTree, open_pinned_file
from .summary import ScanSummary


def index_mounted_file(
    session: Session,
    library: ExternalLibrary,
    entry: PinnedFile,
    *,
    read_path: Path,
    homes: ScanHomes,
    trial_digests: frozenset[str],
    blob_hash: str | None = None,
) -> None:
    """Index a not-yet-known on-disk file as an external (in-place) artifact.

    ``read_path`` reopens the pinned bytes. ``blob_hash`` is the digest the
    scan already computed for them while looking for a move, so they are read
    once. The root is read again, because it may be corrected during a scan and
    what was listed under the old one is then not in the library.
    """
    source_path = Path(entry.path)
    library_id = library.id
    if library_id is None:
        raise ValueError("external library is not stored")
    root = Path(library.root_path).expanduser().resolve(strict=False)
    if root not in source_path.parents:
        raise ExternalRootBindingError("mismatch", "path_outside_library_root")
    digest = blob_hash if blob_hash is not None else sha256_file(read_path)
    file_type = SUFFIX_TO_FILE_TYPE[source_path.suffix.lower()]
    trial = file_type == FileType.GCODE and digest in trial_digests

    def home() -> Collection | None:
        folder = collection_path_for(session, library, source_path)
        if not folder:
            return None
        if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
            return session.get(Collection, library.target_collection_id)
        return homes.mirrored(session, folder)

    persist_artifact(
        session,
        ArtifactCommand(
            model=model_for(
                session, blob_hash=digest, name=source_path.stem, home=home
            ),
            staged_path=source_path,
            original_filename=source_path.name,
            file_type=file_type,
            revision=Revision(
                status=FileRevisionStatus.NEEDS_TEST, manual_promotion_only=True
            )
            if trial
            else Revision(),
            blob_hash=digest,
            design=SourceDesign(digest),
            destination=ExternalIndexed(
                entry.path,
                library_id,
                source_key=entry.key,
                verified_at=utcnow(),
                source_mtime=entry.mtime,
            ),
        ),
    )


@dataclass
class Moves:
    """New paths whose bytes are an absent indexed file's: the file moved.

    ``hashes`` keeps every digest computed to compare, for indexing.
    """

    files: dict[str, IndexedFile] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


def _move_digest(tree: PinnedTree, entry: PinnedFile) -> str:
    with open_pinned_file(tree, entry) as path, path.open("rb") as stream:

        def check_size() -> None:
            if stream.tell() > entry.size:
                raise ExternalRootBindingError("mismatch", "external_file_changed")

        return sha256_stream(stream, on_chunk=check_size)


def find_moves(
    tree: PinnedTree,
    new_paths: Iterable[str],
    absent: Iterable[IndexedFile],
    returning: dict[str, IndexedFile],
) -> Moves:
    """Match new files to absent rows by size, then by content digest.

    Only a new file whose size equals an absent row's is read here, and its
    digest is kept for indexing, so detecting a move never reads more bytes
    than indexing the new file would. A file that cannot be read is left to
    the indexing pass, which records the error.
    """
    moves = Moves()
    by_size: dict[int, list[IndexedFile]] = {}
    for row in absent:
        by_size.setdefault(row.size_bytes, []).append(row)
    for path in chain(returning, new_paths):
        entry = tree.files[path]
        candidates = by_size.get(entry.size)
        owner = returning.get(path)
        if not candidates or (owner is not None and owner not in candidates):
            continue
        try:
            digest = _move_digest(tree, entry)
        except OSError, ExternalRootBindingError:
            continue
        moves.hashes[path] = digest
        eligible = candidates if owner is None else (owner,)
        match = next((row for row in eligible if row.sha256 == digest), None)
        if match is not None:
            candidates.remove(match)
            moves.files[path] = match
    return moves


def _moving_file(
    session: Session,
    library: ExternalLibrary,
    record: IndexedFile,
    tree: PinnedTree,
    entry: PinnedFile,
) -> File | None:
    if not record.manual_promotion_only:
        return session.get(File, record.id)
    begin_write(session, immediate=True)
    row = session.exec(
        select(File)
        .where(
            File.id == record.id,
            File.model_id == record.model_id,
            File.external_library_id == library.id,
            File.path == record.path,
            col(File.is_external).is_(True),
            col(File.manual_promotion_only).is_(True),
            File.ingestion_key == record.ingestion_key,
            File.source_key == record.source_key,
            File.sha256 == record.sha256,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if (
        row is not None
        and tree.current_file(entry) == entry
        and prepare_trial_move(session, row, entry.key, entry.path)
    ):
        return row
    session.commit()
    return None


def _verified_trial(
    tree: PinnedTree, entry: PinnedFile, digest: str
) -> PinnedFile | None:
    """Rehash a touched candidate once, before taking the database writer."""
    current = tree.current_file(entry)
    if current is None or current == entry:
        return current
    try:
        return current if _move_digest(tree, current) == digest else None
    except OSError, ExternalRootBindingError:
        return None


def apply_moves(
    session: Session,
    library: ExternalLibrary,
    tree: PinnedTree,
    moves: Moves,
    indexed: dict[str, IndexedFile],
    summary: ScanSummary,
) -> None:
    """Point each moved row at its new path, in the catalog and in *indexed*.

    A row purged since the comparison has nothing to follow the file: the next
    scan finds the file new.
    """
    moved_models: set[int] = set()
    for path, record in moves.files.items():
        entry = tree.files[path]
        del indexed[record.path]
        if record.manual_promotion_only:
            verified = _verified_trial(tree, entry, record.sha256)
            if verified is None:
                continue
            entry = verified
        row = _moving_file(session, library, record, tree, entry)
        if row is None:
            continue
        move_linked_file(
            session, row, path=path, source_key=entry.key, source_mtime=entry.mtime
        )
        indexed[path] = record
        moved_models.add(record.model_id)
        summary.moved += 1
    follow_moved_models(
        session, library, moved_models, lambda key: mounted_collection(session, key)
    )
