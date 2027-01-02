"""Which linked sources discovery must leave out of the catalog."""

from __future__ import annotations

import hashlib
import re
from base64 import urlsafe_b64encode
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from typing import Iterable
from uuid import uuid4

from sqlalchemy import and_, or_, tuple_
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db import revision_choices
from app.db.models import (
    ExternalLibrary,
    ExternalLibraryTombstone,
    ExternalLibraryTrialDigest,
    File,
    FileRevisionStatus,
    LibrarySourceKind,
    Model,
)
from app.db.scopes import live
from app.db.transactions import begin_write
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
        if _lock_library(session, self.library_id) != LibrarySourceKind.MOUNTED:
            raise ValueError("remote_writeback_disabled")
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
        _remember_trial(session, self.library_id, self.sha256)

    def pending(self, session: Session) -> bool:
        row = _lock_key(session, self.library_id, self.source_key)
        return row is not None and self._owns(row)

    def adopt(self, session: Session, file: File) -> None:
        row = _lock_key(session, self.library_id, self.source_key)
        if row is None or not self._owns(row):
            raise RuntimeError("writeback_claim_changed")
        file.source_key = self.source_key
        row.reason = _MANUAL_REVISION


def _lock_library(session: Session, library_id: int) -> LibrarySourceKind:
    """Serialize review eligibility with the first publication of a new digest."""
    begin_write(session, immediate=True)
    kind = session.exec(
        select(ExternalLibrary.source_kind)
        .where(ExternalLibrary.id == library_id)
        .with_for_update()
    ).one()
    return LibrarySourceKind(kind)


def _remember_trial(session: Session, library_id: int, digest: str) -> None:
    """The Library lock serializes the first reservation of each digest."""
    if session.get(ExternalLibraryTrialDigest, (library_id, digest)) is None:
        session.add(ExternalLibraryTrialDigest(library_id=library_id, sha256=digest))


def _has_trial(session: Session, library_id: int, digest: str) -> bool:
    history = select(ExternalLibraryTrialDigest.library_id).where(
        ExternalLibraryTrialDigest.library_id == library_id,
        ExternalLibraryTrialDigest.sha256 == digest,
    )
    saved = select(File.id).where(
        File.external_library_id == library_id,
        File.sha256 == digest,
        col(File.manual_promotion_only).is_(True),
    )
    reason = col(ExternalLibraryTombstone.reason)
    reserved = select(ExternalLibraryTombstone.id).where(
        ExternalLibraryTombstone.library_id == library_id,
        ExternalLibraryTombstone.sha256 == digest,
        col(ExternalLibraryTombstone.cleared_at).is_(None),
        or_(
            reason.in_(("pending_writeback", _MANUAL_REVISION)),
            reason.like("moved:%"),
            reason.like("copy:%"),
            reason.like("ingest:%"),
        ),
    )
    return session.exec(
        select(or_(history.exists(), saved.exists(), reserved.exists()))
    ).one()


def _copy_identity(ingestion_key: str | None) -> str:
    return ingestion_key if ingestion_key is not None else f"trial-copy:{uuid4().hex}"


def require_trial_review(session: Session, file: File) -> None:
    """A changed or newly recognized trial needs a new choice on the locked Model."""
    file.manual_promotion_only = True
    file.revision_status = FileRevisionStatus.NEEDS_TEST
    if file.is_recommended:
        file.is_recommended = False
        session.flush()
        revision_choices.repair_recommendation(session, file.model_id)


def reserve_trial_copy(
    session: Session,
    library_id: int,
    source_key: str,
    digest: str,
    *,
    ingestion_key: str | None = None,
) -> str | None:
    """Keep the original import key when the edited file already belongs to a Job."""
    if _lock_library(session, library_id) != LibrarySourceKind.MOUNTED:
        return None
    row = _lock_key(session, library_id, source_key)
    if row is not None and row.cleared_at is None:
        raise FileExistsError(source_key)
    if not _has_trial(session, library_id, digest):
        return None
    if row is None:
        row = ExternalLibraryTombstone(library_id=library_id, source_key=source_key)
    row.reason = _MANUAL_REVISION
    row.sha256 = digest
    row.cleared_at = None
    session.add(row)
    return _copy_identity(ingestion_key)


def former_trial_reason(ingestion_key: str | None) -> str | None:
    """Fit a stable marker for the owning slice, independent copy or import in 32 characters."""
    if not ingestion_key:
        return None
    match = re.fullmatch(r"(slice|trial-copy):([0-9a-f]{32})", ingestion_key)
    if not match:
        identity = hashlib.sha256(ingestion_key.encode()).digest()[:16]
        return "ingest:" + urlsafe_b64encode(identity).decode("ascii")
    prefix = "moved:" if match[1] == "slice" else "copy:"
    return prefix + urlsafe_b64encode(bytes.fromhex(match[2])).decode("ascii")


def refresh_trial_reservation(session: Session, file: File, digest: str) -> None:
    """A changed trial keeps its current name and the earlier names it owns."""
    library_id, source_key = file.external_library_id, file.source_key
    if library_id is None or not source_key or not file.manual_promotion_only:
        raise ValueError("external_source_key_missing")
    if _lock_library(session, library_id) != LibrarySourceKind.MOUNTED:
        raise ValueError("remote_writeback_disabled")
    row = _lock_key(session, library_id, source_key)
    if (
        row is None
        or row.reason != _MANUAL_REVISION
        or row.cleared_at is not None
        or file.sha256 is None
        or row.sha256 != file.sha256
    ):
        raise RuntimeError("writeback_claim_changed")
    _remember_trial(session, library_id, file.sha256)
    _remember_trial(session, library_id, digest)
    row.sha256 = digest
    former = former_trial_reason(file.ingestion_key)
    if former is None:
        return
    earlier = session.exec(
        select(ExternalLibraryTombstone)
        .where(
            ExternalLibraryTombstone.library_id == library_id,
            ExternalLibraryTombstone.sha256 == file.sha256,
            col(ExternalLibraryTombstone.cleared_at).is_(None),
            ExternalLibraryTombstone.reason == former,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    for reservation in earlier:
        reservation.sha256 = digest


def _reserved_by_another(
    row: ExternalLibraryTombstone, former: str | None, file: File
) -> bool:
    return row.cleared_at is None and (
        row.reason != former or row.sha256 != file.sha256
    )


def _occupied(
    session: Session, library_id: int, source_key: str, path: str | None = None
) -> bool:
    key = col(File.source_key) == source_key
    location = key if path is None else or_(key, col(File.path) == path)
    return (
        session.exec(
            select(File.id)
            .where(
                File.external_library_id == library_id,
                live(File),
                location,
            )
            .limit(1)
        ).first()
        is not None
    )


def prepare_trial_move(
    session: Session, file: File, source_key: str, path: str
) -> bool:
    """Allow a live move or keep the new name private for a trashed trial."""
    library_id = file.external_library_id
    former = (
        former_trial_reason(file.ingestion_key) if file.manual_promotion_only else None
    )
    if library_id is None or file.sha256 is None:
        return False
    if _lock_library(session, library_id) != LibrarySourceKind.MOUNTED:
        return False
    row = _lock_key(session, library_id, source_key)
    if row is not None and _reserved_by_another(row, former, file):
        return False
    if _occupied(session, library_id, source_key, path):
        return False
    if file.deleted_at is None:
        if not file.manual_promotion_only and _has_trial(
            session, library_id, file.sha256
        ):
            file.ingestion_key = _copy_identity(file.ingestion_key)
            require_trial_review(session, file)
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


def release_for_rediscovery(session: Session, library_id: int, source_key: str) -> bool:
    """Release an unused path without forgetting which bytes require review."""
    begin_write(session, immediate=True)
    row = _lock_key(session, library_id, source_key)
    if (
        row is None
        or row.cleared_at is not None
        or row.reason == "pending_writeback"
        or (
            row.reason == _MANUAL_REVISION
            and _occupied(session, library_id, source_key)
        )
    ):
        return False
    row.cleared_at = utcnow()
    return True


def restore_file_source(session: Session, file: File) -> bool:
    """Reclaim a trial's path after Trash only while that same source is free."""
    library_id, source_key = file.external_library_id, file.source_key
    if library_id is None or not source_key:
        return True
    if (
        file.manual_promotion_only
        and _lock_library(session, library_id) != LibrarySourceKind.MOUNTED
    ):
        return False
    row = _lock_key(session, library_id, source_key)
    if file.manual_promotion_only:
        if (
            row is None
            or row.reason not in ("revision_trashed", _MANUAL_REVISION)
            or row.sha256 != file.sha256
            or _occupied(session, library_id, source_key, file.path)
        ):
            return False
        row.reason = _MANUAL_REVISION
        row.cleared_at = None
    elif row is not None and row.cleared_at is None:
        if row.reason in (_MANUAL_REVISION, "pending_writeback"):
            return False
        row.cleared_at = utcnow()
    return True
