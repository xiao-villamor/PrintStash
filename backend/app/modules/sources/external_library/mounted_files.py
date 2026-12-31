"""Indexing a mounted folder's files in place, and following the ones that move."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    Collection,
    ExternalLibrary,
    ExternalLibraryCollectionMode,
    File,
)
from app.modules.ingestion.ingestion import (
    ArtifactCommand,
    ExternalIndexed,
    SourceDesign,
    persist_artifact,
)
from app.modules.storage.hashing import sha256_file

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
            file_type=SUFFIX_TO_FILE_TYPE[source_path.suffix.lower()],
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


def find_moves(
    tree: PinnedTree, new_paths: Iterable[str], absent: Iterable[IndexedFile]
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
    for path in new_paths:
        entry = tree.files[path]
        candidates = by_size.get(entry.size)
        if not candidates:
            continue
        try:
            with open_pinned_file(tree, entry) as read_path:
                digest = sha256_file(read_path)
        except OSError, ExternalRootBindingError:
            continue
        moves.hashes[path] = digest
        match = next((row for row in candidates if row.sha256 == digest), None)
        if match is not None:
            candidates.remove(match)
            moves.files[path] = match
    return moves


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
        row = session.get(File, record.id)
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
