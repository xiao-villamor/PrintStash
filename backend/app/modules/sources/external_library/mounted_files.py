"""Indexing a mounted folder's files in place, and following the ones that move."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import nullcontext
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db import revision_choices
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    Collection,
    ExternalLibrary,
    ExternalLibraryCollectionMode,
    File,
    FileRevisionStatus,
    FileType,
)
from app.db.session import SessionFactory
from app.db.transactions import begin_write
from app.modules.ingestion.ingestion import (
    ArtifactCommand,
    ArtifactCommitUncertain,
    ExternalIndexed,
    SourceDesign,
    persist_artifact,
)
from app.modules.ingestion.unused_models import withdrawn_on_failure
from app.modules.library.source_tombstones import (
    prepare_trial_move,
    refresh_trial_reservation,
    reserve_trial_copy,
)
from app.modules.storage.hashing import sha256_stream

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
    session_factory: SessionFactory,
    tree: PinnedTree,
    read_path: Path,
    homes: ScanHomes,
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
    digest = blob_hash if blob_hash is not None else _read_digest(read_path, entry)
    file_type = SUFFIX_TO_FILE_TYPE[source_path.suffix.lower()]

    def home() -> Collection | None:
        folder = collection_path_for(session, library, source_path)
        if not folder:
            return None
        if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
            return session.get(Collection, library.target_collection_id)
        return homes.mirrored(session, folder)

    def verify_source(_session: Session, _row: File) -> None:
        tree.verify_file(entry)

    model, created = model_for(
        session, blob_hash=digest, name=source_path.stem, home=home
    )
    with (
        withdrawn_on_failure(
            session, session_factory, model, keep_on=ArtifactCommitUncertain
        )
        if created
        else nullcontext()
    ):
        persist_artifact(
            session,
            ArtifactCommand(
                model=model,
                staged_path=read_path,
                on_recorded=verify_source,
                original_filename=source_path.name,
                file_type=file_type,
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
            session_factory=session_factory,
        )


def prepare_gcode_refresh(
    session: Session, tree: PinnedTree, entry: PinnedFile, file: File, digest: str
) -> bool:
    """An earlier choice cannot authorize the new bytes of a trial."""
    old_digest, model_id = file.sha256, file.model_id
    if old_digest == digest:
        tree.verify_file(entry)
        return True
    library_id, source_key = file.external_library_id, file.source_key
    if not revision_choices.lock_live_model(session, model_id):
        return False
    current = session.get(File, file.id, populate_existing=True, with_for_update=True)
    if (
        current is None
        or file.model_id != model_id
        or file.deleted_at is not None
        or file.external_library_id != library_id
        or file.source_key != source_key
        or file.path != entry.path
        or file.sha256 != old_digest
        or file.file_type != FileType.GCODE
    ):
        return False
    if library_id is None or source_key not in (None, entry.key):
        raise ValueError("external_source_key_mismatch")
    if file.manual_promotion_only:
        refresh_trial_reservation(session, file, digest)
    else:
        key = reserve_trial_copy(
            session, library_id, entry.key, digest, ingestion_key=file.ingestion_key
        )
        if key is not None:
            file.source_key = entry.key
            file.ingestion_key = key
            file.manual_promotion_only = True
    if file.manual_promotion_only:
        file.revision_status = FileRevisionStatus.NEEDS_TEST
        if file.is_recommended:
            file.is_recommended = False
            session.flush()
            revision_choices.repair_recommendation(session, model_id)
    tree.verify_file(entry)
    return True


@dataclass
class Moves:
    """New paths whose bytes are an absent indexed file's: the file moved.

    ``hashes`` keeps every digest computed to compare, for indexing.
    """

    files: dict[str, IndexedFile] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


def _read_digest(path: Path, entry: PinnedFile) -> str:
    with path.open("rb") as stream:

        def check_size() -> None:
            if stream.tell() > entry.size:
                raise ExternalRootBindingError("mismatch", "external_file_changed")

        return sha256_stream(stream, on_chunk=check_size)


def _move_digest(tree: PinnedTree, entry: PinnedFile) -> str:
    with open_pinned_file(tree, entry) as path:
        return _read_digest(path, entry)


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
    if not record.manual_promotion_only and record.file_type != FileType.GCODE:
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
            File.file_type == record.file_type,
            col(File.manual_promotion_only).is_(record.manual_promotion_only),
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


def _verified_move(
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
        if record.manual_promotion_only or record.file_type == FileType.GCODE:
            verified = _verified_move(tree, entry, record.sha256)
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
