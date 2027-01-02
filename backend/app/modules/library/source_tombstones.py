"""Which linked sources discovery must leave out of the catalog."""

from __future__ import annotations

import re
from base64 import urlsafe_b64encode
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from typing import Iterable

from sqlalchemy import and_, or_, tuple_
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import ExternalLibrary, ExternalLibraryTombstone, File, Model
from app.db.scopes import live
from app.modules.administration.audit import insert_audited_rows

_BATCH = 500
_MANUAL_REVISION = "manual_revision"
_MODEL_TRASHED = "model_trashed"


def _lock_key(
    session: Session, library_id: int, source_key: str
) -> ExternalLibraryTombstone | None:
    return session.exec(
        select(ExternalLibraryTombstone)
        .where(
            ExternalLibraryTombstone.library_id == library_id,
            ExternalLibraryTombstone.source_key == source_key,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()


@dataclass(frozen=True)
class PendingWriteback:
    """Keep a generated file out of automatic discovery, even if it leaves and returns."""

    library_id: int
    source_key: str
    sha256: str

    def _owns(self, row: ExternalLibraryTombstone) -> bool:
        return (
            row.reason == "pending_writeback"
            and row.cleared_at is None
            and row.sha256 == self.sha256
        )

    def reserve(self, session: Session) -> None:
        row = _lock_key(session, self.library_id, self.source_key)
        if row is None:
            session.add(
                ExternalLibraryTombstone(
                    library_id=self.library_id,
                    source_key=self.source_key,
                    sha256=self.sha256,
                    reason="pending_writeback",
                )
            )
        elif not self._owns(row):
            raise FileExistsError(self.source_key)

    def pending(self, session: Session) -> bool:
        row = _lock_key(session, self.library_id, self.source_key)
        return row is not None and self._owns(row)

    def adopt(self, session: Session, file: File) -> None:
        row = _lock_key(session, self.library_id, self.source_key)
        if row is None or not self._owns(row):
            raise RuntimeError("writeback_claim_changed")
        file.source_key = self.source_key
        row.reason = _MANUAL_REVISION


def protects_trial(reason: str) -> bool:
    return reason in {"pending_writeback", _MANUAL_REVISION} or reason.startswith(
        "moved:"
    )


def former_trial_reason(ingestion_key: str | None) -> str | None:
    """Keep the original slice UUID losslessly in the 32-character reason."""
    match = re.fullmatch(r"slice:([0-9a-f]{32})", ingestion_key or "")
    if not match:
        return None
    return "moved:" + urlsafe_b64encode(bytes.fromhex(match[1])).decode("ascii")


def _reserved_by_another(
    row: ExternalLibraryTombstone, former: str | None, file: File
) -> bool:
    return row.cleared_at is None and (
        row.reason != former or row.sha256 != file.sha256
    )


def prepare_trial_move(
    session: Session, file: File, source_key: str, path: str
) -> bool:
    """Allow a live move or keep the new name private for a trashed trial."""
    library_id = file.external_library_id
    former = former_trial_reason(file.ingestion_key)
    if library_id is None:
        return False
    row = _lock_key(session, library_id, source_key)
    if row is not None and _reserved_by_another(row, former, file):
        return False
    occupied = session.exec(
        select(File.id)
        .where(
            File.external_library_id == library_id,
            live(File),
            or_(col(File.source_key) == source_key, col(File.path) == path),
        )
        .limit(1)
    ).first()
    if occupied is not None:
        return False
    if file.deleted_at is None:
        return True
    if former is None:
        return False
    if row is None:
        row = ExternalLibraryTombstone(library_id=library_id, source_key=source_key)
    row.reason = former
    row.sha256 = file.sha256
    row.cleared_at = None
    session.add(row)
    return False


def reserve_moved_revision(session: Session, file: File, source_key: str) -> None:
    """Keep both names out of automatic discovery when a trial moves."""
    if not file.manual_promotion_only:
        return
    library_id = file.external_library_id
    if library_id is None:
        raise ValueError("external_library_missing")
    former = former_trial_reason(file.ingestion_key)
    row = _lock_key(session, library_id, source_key)
    if row is None:
        row = ExternalLibraryTombstone(library_id=library_id, source_key=source_key)
    elif _reserved_by_another(row, former, file):
        raise FileExistsError(source_key)
    if former and file.source_key:
        previous = _lock_key(session, library_id, file.source_key)
        if (
            previous is not None
            and previous.cleared_at is None
            and previous.reason == _MANUAL_REVISION
            and previous.sha256 == file.sha256
        ):
            previous.reason = former
    row.reason = _MANUAL_REVISION
    row.sha256 = file.sha256
    row.cleared_at = None
    session.add(row)


def _missing_source_key(file_row: File, library: ExternalLibrary | None) -> str | None:
    if library is None:
        return None
    root = Path(library.root_path).expanduser().resolve(strict=False)
    try:
        return Path(file_row.path).relative_to(root).as_posix()
    except ValueError:
        return None


def _name_sources(
    session: Session, files: Iterable[File]
) -> list[tuple[tuple[int, str], File]]:
    """Pair each linked file with its library and source key, filling in a lost key."""
    libraries: dict[int, ExternalLibrary | None] = {}
    named = []
    for file_row in files:
        library_id = file_row.external_library_id
        if not file_row.is_external or library_id is None:
            continue
        source_key = file_row.source_key
        if not source_key:
            if library_id not in libraries:
                libraries[library_id] = session.get(ExternalLibrary, library_id)
            source_key = _missing_source_key(file_row, libraries[library_id])
            if source_key is None:
                continue
            file_row.source_key = source_key
            session.add(file_row)
        named.append(((library_id, source_key), file_row))
    return named


def record_source_tombstones(
    session: Session, files: Iterable[File], reason: str
) -> None:
    """Persist user intent so discovery cannot immediately resurrect a source.

    A source named by several files is written once for each, in order, so the
    audit log keeps every checksum and the last one stands.
    """
    remaining = _name_sources(session, files)
    while remaining:
        current: dict[tuple[int, str], File] = {}
        repeated = []
        for source, file_row in remaining:
            if source in current:
                repeated.append((source, file_row))
            else:
                current[source] = file_row
        for batch in batched(current.items(), _BATCH, strict=False):
            _write_tombstones(session, dict(batch), reason[:32])
        remaining = repeated


def _write_tombstones(
    session: Session, files: Mapping[tuple[int, str], File], reason: str
) -> None:
    known = {
        (row.library_id, row.source_key): row
        for row in session.exec(
            select(ExternalLibraryTombstone).where(
                tuple_(
                    col(ExternalLibraryTombstone.library_id),
                    col(ExternalLibraryTombstone.source_key),
                ).in_(files)
            )
        )
    }
    added: dict[int, list[ExternalLibraryTombstone]] = {}
    for source, file_row in files.items():
        tombstone = known.get(source)
        if tombstone is None:
            library_id, source_key = source
            tombstone = ExternalLibraryTombstone(
                library_id=library_id, source_key=source_key
            )
            added.setdefault(library_id, []).append(tombstone)
        else:
            session.add(tombstone)
        tombstone.sha256 = file_row.sha256
        tombstone.reason = reason
        tombstone.cleared_at = None
    for rows in added.values():
        insert_audited_rows(
            session, rows, ExternalLibraryTombstone.source_key, log_identity=True
        )


def _discovery_follows_model():
    return and_(live(File), col(File.manual_promotion_only).is_(False))


def record_model_tombstones(session: Session, models: Iterable[Model]) -> None:
    ids = [model.id for model in models if model.id is not None]
    for batch in batched(ids, _BATCH, strict=False):
        position = {model_id: index for index, model_id in enumerate(batch)}
        files = session.exec(
            select(File).where(
                col(File.model_id).in_(batch),
                col(File.external_library_id).is_not(None),
                _discovery_follows_model(),
            )
        ).all()
        record_source_tombstones(
            session,
            sorted(files, key=lambda row: (position[row.model_id], row.version)),
            _MODEL_TRASHED,
        )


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
        .where(
            col(File.model_id).in_([model.id for model in models]),
            _discovery_follows_model(),
            ExternalLibraryTombstone.reason == _MODEL_TRASHED,
        )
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
        if file_row.manual_promotion_only:
            tombstone.reason = _MANUAL_REVISION
        else:
            tombstone.cleared_at = utcnow()
        session.add(tombstone)
