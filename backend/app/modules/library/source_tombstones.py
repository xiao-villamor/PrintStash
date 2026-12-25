"""Which linked sources discovery must leave out because the user trashed them."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from sqlalchemy import and_
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import ExternalLibrary, ExternalLibraryTombstone, File, Model


def record_source_tombstone(session: Session, file_row: File, reason: str) -> None:
    """Persist user intent so discovery cannot immediately resurrect a source."""
    if not file_row.is_external or file_row.external_library_id is None:
        return
    source_key = file_row.source_key
    if not source_key:
        library = session.get(ExternalLibrary, file_row.external_library_id)
        if library is None:
            return
        try:
            source_key = (
                Path(file_row.path)
                .relative_to(Path(library.root_path).expanduser().resolve(strict=False))
                .as_posix()
            )
        except ValueError:
            return
        file_row.source_key = source_key
        session.add(file_row)
    tombstone = session.exec(
        select(ExternalLibraryTombstone).where(
            ExternalLibraryTombstone.library_id == file_row.external_library_id,
            ExternalLibraryTombstone.source_key == source_key,
        )
    ).first()
    if tombstone is None:
        tombstone = ExternalLibraryTombstone(
            library_id=file_row.external_library_id,
            source_key=source_key,
        )
    tombstone.sha256 = file_row.sha256
    tombstone.reason = reason[:32]
    tombstone.cleared_at = None
    session.add(tombstone)


def record_model_tombstones(session: Session, model: Model) -> None:
    if model.id is None:
        return
    for file_row in session.exec(select(File).where(File.model_id == model.id)).all():
        record_source_tombstone(session, file_row, "model_trashed")


def clear_model_tombstones(session: Session, models: Iterable[Model]) -> None:
    now = utcnow()
    for tombstone in session.exec(
        select(ExternalLibraryTombstone)
        .join(
            File,
            and_(
                col(File.external_library_id) == ExternalLibraryTombstone.library_id,
                col(File.source_key) == ExternalLibraryTombstone.source_key,
            ),
        )
        .where(col(File.model_id).in_([model.id for model in models]))
    ):
        if tombstone.cleared_at is None:
            tombstone.cleared_at = now
            session.add(tombstone)


def clear_file_tombstone(session: Session, file_row: File) -> None:
    if file_row.external_library_id is None or not file_row.source_key:
        return
    tombstone = session.exec(
        select(ExternalLibraryTombstone).where(
            ExternalLibraryTombstone.library_id == file_row.external_library_id,
            ExternalLibraryTombstone.source_key == file_row.source_key,
            ExternalLibraryTombstone.cleared_at == None,  # noqa: E711
        )
    ).first()
    if tombstone is not None:
        tombstone.cleared_at = utcnow()
        session.add(tombstone)
