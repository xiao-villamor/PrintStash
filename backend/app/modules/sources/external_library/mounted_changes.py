"""How a mounted folder's listing differs from what the catalog indexes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session, col, select

from app.db.models import SUFFIX_TO_FILE_TYPE, ExternalLibraryTombstone, File, FileType
from app.modules.library.source_tombstones import former_trial_reason, protects_trial

from .. import archived_models
from .indexed_files import IndexedFile, read_indexed_files
from .mounted_archives import ArchiveMoves, find_archive_moves
from .mounted_files import Moves, find_moves
from .pinned_tree import PinnedTree
from .retirement import RetirementProposal


@dataclass(frozen=True)
class MountedChanges:
    """One comparison, made before any catalog row changes.

    ``indexed`` holds the indexed files in scope by path; following the moves
    updates it. ``missing`` are the ones gone, moves excluded.
    ``vanished_archives`` are the indexed archives no longer listed.
    """

    indexed: dict[str, IndexedFile]
    tombstones: frozenset[str]
    trial_digests: frozenset[str]
    moves: Moves
    missing: list[IndexedFile]
    vanished_archives: dict[str, archived_models.IndexedArchive]
    archive_moves: ArchiveMoves
    proposal: RetirementProposal


@dataclass(frozen=True)
class _Reservations:
    owners: dict[str, IndexedFile | None]
    trial_digests: frozenset[str]


def _reservations(
    session: Session, library_id: int, absent: list[IndexedFile]
) -> _Reservations:
    """Only a live trial missing at its current location may return to a former name."""
    owners = {
        (reason, row.sha256): row
        for row in absent
        if row.manual_promotion_only
        and (reason := former_trial_reason(row.ingestion_key)) is not None
    }
    reservations = session.exec(
        select(
            ExternalLibraryTombstone.source_key,
            ExternalLibraryTombstone.reason,
            ExternalLibraryTombstone.sha256,
        ).where(
            ExternalLibraryTombstone.library_id == library_id,
            col(ExternalLibraryTombstone.cleared_at).is_(None),
        )
    )
    paths: dict[str, IndexedFile | None] = {}
    trials: set[str] = set()
    for key, reason, digest in reservations:
        paths[key] = owners.get((reason, digest)) if digest is not None else None
        if digest is not None and protects_trial(reason):
            trials.add(digest)
    return _Reservations(paths, frozenset(trials))


def _known_trials(
    session: Session, library_id: int, reserved: _Reservations, unclaimed: list[str]
) -> frozenset[str]:
    """A copy can inherit the review requirement, never the original's identity."""
    if not any(
        SUFFIX_TO_FILE_TYPE.get(Path(path).suffix.lower()) == FileType.GCODE
        for path in unclaimed
    ):
        return frozenset()
    records = session.exec(
        select(File.sha256).where(
            File.external_library_id == library_id,
            col(File.manual_promotion_only).is_(True),
        )
    )
    return reserved.trial_digests.union(records)


def compare_with_catalog(
    session: Session,
    library_id: int,
    root: Path,
    scope: tuple[str, ...],
    tree: PinnedTree,
    *,
    indexing: bool,
) -> MountedChanges:
    """Match a complete listing of *scope* to the catalog.

    Reads files only to recognise a move, and writes nothing.
    """
    indexed = read_indexed_files(session, library_id, root, scope)
    absent = [row for path, row in indexed.items() if path not in tree.files]
    reserved = _reservations(session, library_id, absent)
    new_paths: list[str] = []
    returning: dict[str, IndexedFile] = {}
    for path, entry in tree.files.items():
        if path in indexed:
            continue
        if entry.key not in reserved.owners:
            new_paths.append(path)
        elif (owner := reserved.owners[entry.key]) is not None:
            returning[path] = owner
    moves = find_moves(tree, new_paths, absent, returning)
    moved_ids = {row.id for row in moves.files.values()}
    missing = [row for row in absent if row.id not in moved_ids]
    listed = {entry.key: entry for entry in tree.archives.values()}
    archives = archived_models.indexed_archive_keys(
        session, library_id, under="/".join(scope) if scope else None
    )
    vanished = (
        archived_models.indexed_archives(
            session, library_id, archive_keys=archives.difference(listed)
        )
        if indexing
        else {}
    )
    archive_moves = find_archive_moves(
        tree, [key for key in listed if key not in archives], listed, vanished
    )
    return MountedChanges(
        indexed=indexed,
        tombstones=frozenset(reserved.owners),
        trial_digests=_known_trials(session, library_id, reserved, new_paths),
        moves=moves,
        missing=missing,
        vanished_archives=vanished,
        archive_moves=archive_moves,
        proposal=RetirementProposal.compare(
            indexed_files=len(indexed),
            missing_files=len(missing),
            archives=archives,
            present_archives={*listed, *archive_moves.origins.values()},
            indexing=indexing,
        ),
    )
