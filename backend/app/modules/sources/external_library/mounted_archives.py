"""Reading a mounted source's archives, and following the ones that move."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlmodel import Session, select

from app.core.logging import get_logger
from app.db.models import ExternalLibrary, SourceArchive

from .. import archived_models
from ..root_binding import ExternalRootBindingError
from .pinned_tree import PinnedFile, PinnedTree, open_pinned_file
from .summary import ScanSummary

logger = get_logger(__name__)


@dataclass
class ArchiveMoves:
    """Archives found at a new key holding what a vanished archive held.

    ``origins`` maps the new key to the vanished one. ``readings`` keeps what
    was read to compare, so no archive is read twice.
    """

    origins: dict[str, str] = field(default_factory=dict)
    readings: dict[str, archived_models.ArchiveReading] = field(default_factory=dict)


def find_archive_moves(
    tree: PinnedTree,
    listed: Mapping[str, PinnedFile],
    indexed: Mapping[str, archived_models.IndexedArchive],
) -> ArchiveMoves:
    """Match new archives to vanished indexed ones by size, then by contents.

    Only a new archive of a vanished one's size is read here, and its reading
    is kept for indexing, so detecting a move reads nothing indexing would
    not. An archive that cannot be read is left to indexing, which records
    the error.
    """
    moves = ArchiveMoves()
    vanished = {key: archive for key, archive in indexed.items() if key not in listed}
    sizes = {archive.size for archive in vanished.values()}
    for key, entry in listed.items():
        if key in indexed or entry.size not in sizes:
            continue
        try:
            with open_pinned_file(tree, entry) as read_path:
                reading = archived_models.read_archive(read_path, key)
        except OSError, ExternalRootBindingError:
            continue
        moves.readings[key] = reading
        origin = archived_models.find_move(
            key,
            archived_models.ArchiveSignature(entry.size, entry.mtime),
            reading,
            {
                old: archive
                for old, archive in vanished.items()
                if old not in moves.origins.values()
            },
        )
        if origin is not None:
            moves.origins[key] = origin
    return moves


def index_mounted_archives(
    session: Session,
    library: ExternalLibrary,
    tree: PinnedTree,
    readings: Mapping[str, archived_models.ArchiveReading],
    placement: archived_models.ArchivePlacement,
    outcome: archived_models.ArchiveOutcome,
    summary: ScanSummary,
) -> None:
    """Read each listed archive not indexed at its signature, and apply it.

    An archive that cannot be read this time keeps the models it had: the
    failure is the scan's error, not evidence of what the archive holds.
    """
    indexed_rows = {
        row.source_key: row
        for row in session.exec(
            select(SourceArchive).where(SourceArchive.library_id == library.id)
        ).all()
    }
    for entry in tree.archives.values():
        key = entry.key
        signature = archived_models.ArchiveSignature(entry.size, entry.mtime)
        try:
            reading = readings.get(key)
            if reading is None:
                if archived_models.indexed_at(indexed_rows.get(key), signature):
                    continue
                with open_pinned_file(tree, entry) as read_path:
                    reading = archived_models.read_archive(read_path, key)
            archived_models.apply_reading(
                session, library, key, signature, reading, placement, outcome
            )
        except Exception as exc:  # noqa: BLE001 — per-archive boundary
            session.rollback()
            logger.exception("scan[lib=%s] failed on archive %s", library.id, key)
            summary.errors.append(f"{entry.path}: {exc}")
