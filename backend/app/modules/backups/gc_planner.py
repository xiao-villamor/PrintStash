"""Fail-closed garbage collection planning and authorization.

Discovery only creates an immutable preview.  A different transition binds
that preview to an exact recent backup on an independent provider.  Catalog
rows and owned storage receipts are untouched until the quarantine deadline
has elapsed and every piece of evidence is revalidated.
"""

from __future__ import annotations

import hashlib
import heapq
import hmac
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import assert_never

from sqlalchemy import NotNullable, func, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, col, select

import app.modules.backups.backup.catalogue as backup_catalogue
import app.modules.backups.backup.targets as backup_targets
import app.modules.backups.backup.verification as backup_verification
from app.core.config import settings
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    Collection,
    Document,
    File,
    GcItem,
    GcRun,
    GcRunState,
    Model,
    ModelCover,
    ModelProvenanceSource,
    ModelSourceCover,
    MultipartModel,
    OwnedStorageObject,
    Printer,
    PrintJob,
    PrintPhoto,
    PrintTimelapse,
    RestoreMarker,
    RevisionProject,
    StorageObjectState,
)
from app.db.scopes import trashed
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.backups.backup.contracts import BackupMeta
from app.modules.backups.backup.receipt_cleanup import reclaim_receipt
from app.modules.backups.backup_catalogue import BackupIdentityConflictError
from app.modules.library import collection_covers
from app.modules.storage.storage_backend.contracts import (
    StorageConfigurationError,
    StorageTier,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_identity import independent_evidence
from app.modules.storage.storage_ownership import (
    provider_ref_for_backend,
    sweep_orphaned_publications,
)
from app.runtime.maintenance import guarded_destructive_operation

logger = get_logger(__name__)
_DOCUMENT_IMAGE_RE = re.compile(
    r"/api/v1/documents/(\d+)/images/([0-9a-f]{64}\.(?:png|jpe?g|gif|webp))"
)
_COLLECTION_IMAGE_RE = re.compile(
    r"/api/v1/collections/(\d+)/images/([0-9a-f]{64}\.(?:png|jpe?g|gif|webp))"
)
_MAX_RESOURCES = 25
_MAX_KEYS = 100
_MAX_BYTES = 1024 * 1024 * 1024
_BACKUP_MAX_AGE = timedelta(hours=24)
_UNREADABLE_BACKUP = (
    OperationError,
    FileNotFoundError,
    BackupIdentityConflictError,
    StorageConfigurationError,
)

type _Resource = Model | MultipartModel | Document | File | Collection | Printer
_RESOURCE_TYPES: dict[str, type[_Resource]] = {
    "model": Model,
    "multipart_model": MultipartModel,
    "document": Document,
    "file": File,
    "collection": Collection,
    "printer": Printer,
}


class GcSafetyError(RuntimeError):
    """A destructive transition lacks one of its required proofs."""


@dataclass(frozen=True)
class BackupWitness:
    backup_id: str
    source_ref: str
    provider_ref: str
    archive_sha256: str
    verified_at: datetime
    active_identity_evidence: dict | None = None
    backup_identity_evidence: dict | None = None


@dataclass(frozen=True)
class _ExpiredModel:
    id: int
    deleted_at: datetime


@dataclass(frozen=True)
class _Candidate:
    kind: str
    resource_id: int
    deleted_at: datetime
    key_count: int
    size_bytes: int
    # Collection nesting: equally old collections are planned children first.
    depth: int = 0


def _restore_generation(session: Session) -> str:
    rows = session.exec(
        select(RestoreMarker).order_by(col(RestoreMarker.id).asc())
    ).all()
    payload = [
        (
            row.id,
            row.operation_nonce,
            row.archive_sha256,
            row.state,
            row.updated_at.isoformat(),
        )
        for row in rows
    ]
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _stable_iso(value: datetime) -> str:
    """Normalize timestamps across SQLite's timezone-naive round trip."""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat()


def _active_provider_ref() -> str:
    backend = get_backend()
    return provider_ref_for_backend(backend)


def _file_metrics(file_row: File) -> tuple[int, int]:
    if file_row.is_external:
        return 0, 0
    # Primary, current + legacy thumbnail, and the shared STL conversion cache.
    # This is an upper bound: limits must fail safe even when an optional key is
    # absent or shared with another revision.
    return 4, max(0, int(file_row.size_bytes))


def _photo_bytes(session: Session, jobs: ColumnElement[bool]) -> int:
    """Photos of the purged prints, bounded by their bytes instead of their number.

    A Model printed a hundred times has a hundred small photos. Counted as keys,
    it could never fit a plan and would hold back everything that expired later.
    """
    return int(
        session.exec(
            select(func.coalesce(func.sum(col(PrintPhoto.size_bytes)), 0))
            .select_from(PrintPhoto)
            .join(PrintJob, col(PrintJob.id) == col(PrintPhoto.job_id))
            .where(jobs)
        ).one()
    ) + int(
        session.exec(
            select(func.coalesce(func.sum(col(PrintTimelapse.size_bytes)), 0))
            .select_from(PrintTimelapse)
            .join(PrintJob, col(PrintJob.id) == col(PrintTimelapse.job_id))
            .where(jobs, col(PrintTimelapse.sha256).is_not(None))
        ).one()
    )


def _project_metrics(session: Session, files: ColumnElement[bool]) -> tuple[int, int]:
    """The projects that leave with these Revisions, at most one for each."""
    count, size = session.exec(
        select(
            func.count(), func.coalesce(func.sum(col(RevisionProject.size_bytes)), 0)
        )
        .select_from(RevisionProject)
        .join(File, col(File.id) == col(RevisionProject.file_id))
        .where(files)
    ).one()
    return int(count), int(size)


def _trash_snapshot(row: _Resource | _ExpiredModel) -> tuple[int, datetime]:
    """The id and deletion date a plan records for a row read from the Trash."""
    if row.id is None or row.deleted_at is None:
        raise GcSafetyError("gc_candidate_changed")
    return row.id, row.deleted_at


def _model_candidate(session: Session, row: Model | _ExpiredModel) -> _Candidate:
    files = session.exec(select(File).where(File.model_id == row.id)).all()
    key_count = 0
    size_bytes = 0
    for file_row in files:
        file_keys, file_bytes = _file_metrics(file_row)
        key_count += file_keys
        size_bytes += file_bytes
    project_keys, project_bytes = _project_metrics(
        session, col(File.model_id) == row.id
    )
    key_count += project_keys
    size_bytes += project_bytes
    chosen_cover = session.get(ModelCover, row.id)
    if chosen_cover is not None:
        key_count += 1
        size_bytes += chosen_cover.size_bytes
    cover_count = session.exec(
        select(func.count(col(ModelSourceCover.id)))
        .select_from(ModelSourceCover)
        .join(ModelProvenanceSource)
        .where(ModelProvenanceSource.model_id == row.id)
    ).one()
    for document in session.exec(select(Document).where(Document.model_id == row.id)):
        key_count += _document_key_count(document)
        size_bytes += document.size_bytes or 0
    size_bytes += _photo_bytes(
        session,
        col(PrintJob.file_id).in_(select(col(File.id)).where(File.model_id == row.id)),
    )
    resource_id, deleted_at = _trash_snapshot(row)
    return _Candidate(
        kind="model",
        resource_id=resource_id,
        deleted_at=deleted_at,
        key_count=key_count + int(cover_count),
        size_bytes=size_bytes,
    )


def _document_key_count(row: Document) -> int:
    images = {
        name
        for document_id, name in _DOCUMENT_IMAGE_RE.findall(row.body or "")
        if int(document_id) == row.id
    }
    return int(bool(row.filename)) + len(images)


def _document_candidate(row: Document) -> _Candidate:
    resource_id, deleted_at = _trash_snapshot(row)
    return _Candidate(
        kind="document",
        resource_id=resource_id,
        deleted_at=deleted_at,
        key_count=_document_key_count(row),
        size_bytes=0,
    )


def _multipart_candidate(row: MultipartModel) -> _Candidate:
    resource_id, deleted_at = _trash_snapshot(row)
    return _Candidate(
        kind="multipart_model",
        resource_id=resource_id,
        deleted_at=deleted_at,
        key_count=int(bool(row.cover_filename)),
        size_bytes=row.cover_size_bytes or 0,
    )


def _file_candidate(session: Session, row: File) -> _Candidate:
    resource_id, deleted_at = _trash_snapshot(row)
    key_count, size_bytes = _file_metrics(row)
    project_keys, project_bytes = _project_metrics(session, col(File.id) == row.id)
    key_count += project_keys
    size_bytes += project_bytes
    size_bytes += _photo_bytes(session, col(PrintJob.file_id) == row.id)
    return _Candidate(
        kind="file",
        resource_id=resource_id,
        deleted_at=deleted_at,
        key_count=key_count,
        size_bytes=size_bytes,
    )


def _printer_candidate(row: Printer) -> _Candidate:
    resource_id, deleted_at = _trash_snapshot(row)
    return _Candidate(
        kind="printer",
        resource_id=resource_id,
        deleted_at=deleted_at,
        key_count=0,
        size_bytes=0,
    )


def _collection_candidate(row: Collection) -> _Candidate:
    images = {
        name
        for collection_id, name in _COLLECTION_IMAGE_RE.findall(row.readme or "")
        if int(collection_id) == row.id
    }
    cover = collection_covers.image_filename(row)
    if cover is not None:
        images.add(cover)
    resource_id, deleted_at = _trash_snapshot(row)
    return _Candidate(
        kind="collection",
        resource_id=resource_id,
        deleted_at=deleted_at,
        key_count=len(images),
        size_bytes=0,
        depth=row.path.count("/"),
    )


def _purgeable_collections(
    session: Session, collections: Iterable[Collection]
) -> list[Collection]:
    """Expired collections nothing live still needs, children before parents.

    A collection that an active import, a live row or an unexpired child still
    references stays in the Trash and is logged, so one blocked collection
    never fails the whole plan. Children come first, so a bounded plan that
    stops early keeps a parent rather than a child it would depend on.
    """
    from app.modules.library.trash import collection_purge_blocker

    eligible: list[Collection] = []
    purging: set[int] = set()
    for row in sorted(collections, key=lambda item: item.path.count("/"), reverse=True):
        collection_id = stored_id(row)
        blocker = collection_purge_blocker(session, collection_id, purging=purging)
        if blocker is None:
            eligible.append(row)
            purging.add(collection_id)
        else:
            logger.warning(
                "gc skipped blocked collection",
                extra={"collection_id": collection_id, "reason": blocker},
            )
    return eligible


type _PoolEntry = _ExpiredModel | _Candidate


def _candidate_order(entry: _PoolEntry) -> tuple[datetime, str, int, int]:
    if isinstance(entry, _ExpiredModel):
        return entry.deleted_at, "model", 0, entry.id
    return entry.deleted_at, entry.kind, -entry.depth, entry.resource_id


def _expired_models(session: Session, cutoff: datetime) -> Iterator[_ExpiredModel]:
    rows = session.exec(
        select(NotNullable(col(Model.id)), NotNullable(col(Model.deleted_at)))
        .where(trashed(Model), col(Model.deleted_at) <= cutoff)
        .execution_options(yield_per=512)
    )
    cached = {
        inspect(row).identity: row.deleted_at
        for row in session.identity_map.values()
        if isinstance(row, Model) and "deleted_at" not in inspect(row).unloaded
    }
    for model_id, deleted_at in rows:
        snapshot = cached.get((model_id,), deleted_at)
        if snapshot is None:
            raise GcSafetyError("gc_candidate_changed")
        yield _ExpiredModel(model_id, snapshot)


def _candidate_pool(session: Session, cutoff: datetime) -> tuple[list[_PoolEntry], int]:
    """Every expired Model absorbs its children, even beyond the preview limit."""
    model_ids: set[int] = set()

    def models() -> Iterator[_ExpiredModel]:
        for model in _expired_models(session, cutoff):
            model_ids.add(model.id)
            yield model

    oldest = heapq.nsmallest(_MAX_RESOURCES, models(), key=_candidate_order)
    documents = session.exec(
        select(Document).where(
            trashed(Document),
            col(Document.deleted_at) <= cutoff,
        )
    ).all()
    files = session.exec(
        select(File).where(
            trashed(File),
            col(File.deleted_at) <= cutoff,
        )
    ).all()
    collections = session.exec(
        select(Collection).where(
            trashed(Collection),
            col(Collection.deleted_at) <= cutoff,
        )
    ).all()
    printers = session.exec(
        select(Printer).where(trashed(Printer), col(Printer.deleted_at) <= cutoff)
    ).all()
    candidates: list[_PoolEntry] = list(oldest)
    candidates.extend(
        _document_candidate(row) for row in documents if row.model_id not in model_ids
    )
    candidates.extend(
        _multipart_candidate(row)
        for row in session.exec(
            select(MultipartModel).where(
                trashed(MultipartModel), col(MultipartModel.deleted_at) <= cutoff
            )
        ).all()
    )
    candidates.extend(
        _file_candidate(session, row) for row in files if row.model_id not in model_ids
    )
    candidates.extend(
        _collection_candidate(row)
        for row in _purgeable_collections(session, collections)
    )
    candidates.extend(_printer_candidate(row) for row in printers)
    count = len(candidates) + len(model_ids) - len(oldest)
    return sorted(candidates, key=_candidate_order), count


def _resource_limit(session: Session) -> int:
    model_count = int(session.exec(select(func.count(col(Model.id)))).one())
    one_percent = max(1, model_count // 100)
    return min(_MAX_RESOURCES, one_percent)


def _select_bounded(session: Session, pool: Iterable[_PoolEntry]) -> list[_Candidate]:
    selected: list[_Candidate] = []
    keys = 0
    size = 0
    resource_limit = _resource_limit(session)
    collections: set[int] = set()
    for entry in pool:
        if len(selected) >= resource_limit:
            break
        candidate = (
            _model_candidate(session, entry)
            if isinstance(entry, _ExpiredModel)
            else entry
        )
        if keys + candidate.key_count > _MAX_KEYS:
            break
        if size + candidate.size_bytes > _MAX_BYTES:
            break
        if candidate.kind == "collection":
            # A parent purges only after its children; one whose child is not
            # in this plan waits for a later one.
            children = session.exec(
                select(NotNullable(col(Collection.id))).where(
                    Collection.parent_id == candidate.resource_id
                )
            ).all()
            if not collections.issuperset(children):
                continue
            collections.add(candidate.resource_id)
        selected.append(candidate)
        keys += candidate.key_count
        size += candidate.size_bytes
    return selected


def _digest_payload(run: GcRun, items: list[GcItem]) -> bytes:
    payload = {
        "cutoff_at": _stable_iso(run.cutoff_at),
        "retention_days": run.retention_days,
        "active_provider_ref": run.active_provider_ref,
        "restore_generation": run.restore_generation,
        "items": [
            {
                "kind": item.resource_kind,
                "id": item.resource_id,
                "deleted_at": _stable_iso(item.deleted_at_snapshot),
                "keys": item.key_count,
                "bytes": item.size_bytes,
            }
            for item in sorted(
                items, key=lambda value: (value.resource_kind, value.resource_id)
            )
        ],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def create_plan(
    session: Session,
    *,
    retention_days: int,
    requested_by: int | None,
    scheduled: bool = False,
) -> GcRun:
    """Persist a bounded preview without claiming or deleting anything."""
    if retention_days < 0:
        raise GcSafetyError("gc_retention_disabled")
    active = session.exec(select(GcRun.id).where(GcRun.active_slot == 1)).first()
    if active is not None:
        raise GcSafetyError("gc_plan_active")
    cutoff = utcnow() - timedelta(days=retention_days)
    pool, pool_count = _candidate_pool(session, cutoff)
    selected = _select_bounded(session, pool)
    run = GcRun(
        digest="0" * 64,
        retention_days=retention_days,
        cutoff_at=cutoff,
        resource_count=len(selected),
        candidate_pool_count=pool_count,
        key_count=sum(item.key_count for item in selected),
        size_bytes=sum(item.size_bytes for item in selected),
        scheduled=scheduled,
        requested_by=requested_by,
        active_provider_ref=_active_provider_ref(),
        restore_generation=_restore_generation(session),
    )
    try:
        session.add(run)
        session.flush()
        run_id = stored_id(run)
        items = [
            GcItem(
                run_id=run_id,
                resource_kind=item.kind,
                resource_id=item.resource_id,
                deleted_at_snapshot=item.deleted_at,
                key_count=item.key_count,
                size_bytes=item.size_bytes,
            )
            for item in selected
        ]
        session.add_all(items)
        session.flush()
        run.digest = hashlib.sha256(_digest_payload(run, items)).hexdigest()
        run.updated_at = utcnow()
        session.add(run)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise GcSafetyError("gc_plan_active") from exc
    session.refresh(run)
    return run


def _parse_created_at(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except TypeError, ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def find_backup_witness() -> BackupWitness | None:
    """Return the newest exact backup proof on an independent failure domain."""

    active = _active_provider_ref()
    now = utcnow()
    for meta in backup_catalogue.list_backup_sources():
        created_at = _parse_created_at(meta.created_at)
        if (
            created_at is None
            or now - created_at > _BACKUP_MAX_AGE
            or meta.location not in {"s3", "opendal:s3"}
            or not meta.source_ref
            or not meta.provider_ref
            or meta.provider_ref == active
            or not meta.archive_sha256
        ):
            continue
        evidence = source_identity_evidence(meta)
        if evidence is None:
            continue
        try:
            verification = backup_verification.verify_backup(
                meta.id, source_ref=meta.source_ref
            )
        except _UNREADABLE_BACKUP as exc:
            logger.warning("backup witness %s skipped", meta.id, exc_info=exc)
            continue
        if not verification.valid or not verification.app_compatible:
            continue
        if source_identity_evidence(meta) != evidence:
            continue
        return BackupWitness(
            backup_id=meta.id,
            source_ref=meta.source_ref,
            provider_ref=meta.provider_ref,
            archive_sha256=meta.archive_sha256,
            verified_at=now,
            active_identity_evidence=evidence[0],
            backup_identity_evidence=evidence[1],
        )
    return None


def source_identity_evidence(meta: BackupMeta) -> tuple[dict, dict] | None:
    """Prove a remote copy is stored apart from the vault, or ``None``."""
    if meta.location == "s3":
        target = backup_targets.configured_s3_target()
        if target is None or target.provider_ref != meta.provider_ref:
            return None
        storage_target = target.storage_target
    elif meta.location == "opendal:s3":
        from app.modules.backups.backup_destination import destination_for_ownership

        if meta.source_ref != backup_targets.source_reference(
            location=meta.location,
            namespace=meta.namespace,
            path=meta.path,
            provider_ref=meta.provider_ref,
        ):
            return None
        with get_session_factory().scoped_session() as session:
            row = session.exec(
                select(OwnedStorageObject).where(
                    OwnedStorageObject.provider_ref == meta.provider_ref,
                    OwnedStorageObject.namespace == meta.namespace,
                    OwnedStorageObject.key == meta.path,
                    col(OwnedStorageObject.object_kind).in_(
                        ("backup", "backup-legacy")
                    ),
                    OwnedStorageObject.state == StorageObjectState.COMMITTED,
                )
            ).first()
            if (
                row is None
                or not row.token
                or not row.sha256
                or row.sha256 != meta.archive_sha256
            ):
                return None
            destination = destination_for_ownership(row)
            if destination is None:
                return None
            storage_target = destination.backend.storage_target
        if storage_target is None or storage_target.transport != "s3":
            return None
    else:
        return None
    return independent_evidence(get_backend().storage_target, storage_target)


def _serialize_evidence(evidence: dict) -> str:
    return json.dumps(evidence, sort_keys=True, separators=(",", ":"))


def _items(session: Session, run_id: int) -> list[GcItem]:
    return list(
        session.exec(
            select(GcItem).where(GcItem.run_id == run_id).order_by(col(GcItem.id).asc())
        ).all()
    )


def _resource(session: Session, item: GcItem) -> _Resource:
    """The row an item names; a plan cannot proceed once one is gone."""
    resource_type = _RESOURCE_TYPES.get(item.resource_kind)
    resource = session.get(resource_type, item.resource_id) if resource_type else None
    if resource is None:
        raise GcSafetyError("gc_candidate_changed")
    return resource


def _revalidate_plan(session: Session, run: GcRun) -> list[GcItem]:
    items = _items(session, stored_id(run))
    if hashlib.sha256(_digest_payload(run, items)).hexdigest() != run.digest:
        raise GcSafetyError("gc_digest_changed")
    if _restore_generation(session) != run.restore_generation:
        raise GcSafetyError("gc_restore_generation_changed")
    if _active_provider_ref() != run.active_provider_ref:
        raise GcSafetyError("gc_provider_changed")
    for item in items:
        resource = _resource(session, item)
        if (
            resource.deleted_at is None
            or resource.deleted_at != item.deleted_at_snapshot
            or (not isinstance(resource, Printer) and resource.purge_token is not None)
        ):
            raise GcSafetyError("gc_candidate_changed")
    return items


def approve_plan(session: Session, run_id: int, digest: str, actor_id: int) -> GcRun:
    run = session.get(GcRun, run_id)
    if run is None:
        raise GcSafetyError("gc_plan_not_found")
    if run.state != GcRunState.PREVIEW:
        raise GcSafetyError("gc_plan_not_preview")
    if not hmac.compare_digest(digest, run.digest):
        raise GcSafetyError("gc_digest_mismatch")
    _revalidate_plan(session, run)
    if get_backend().capabilities.tier is not StorageTier.VERIFIED:
        raise GcSafetyError("gc_verified_storage_required")
    witness = find_backup_witness()
    if (
        witness is None
        or witness.active_identity_evidence is None
        or witness.backup_identity_evidence is None
    ):
        raise GcSafetyError("gc_backup_required")
    # Verification may take long enough for another request to restore a
    # candidate. Re-read committed rows instead of the session identity map.
    session.expire_all()
    _revalidate_plan(session, run)
    if get_backend().capabilities.tier is not StorageTier.VERIFIED:
        raise GcSafetyError("gc_verified_storage_required")
    now = utcnow()
    run.state = GcRunState.QUARANTINED
    run.approved_by = actor_id
    run.approved_at = now
    run.quarantine_until = now + timedelta(days=int(settings.gc_quarantine_days))
    run.backup_id = witness.backup_id
    run.backup_source_ref = witness.source_ref
    run.backup_provider_ref = witness.provider_ref
    run.backup_archive_sha256 = witness.archive_sha256
    run.backup_verified_at = witness.verified_at
    run.active_identity_evidence = _serialize_evidence(witness.active_identity_evidence)
    run.backup_identity_evidence = _serialize_evidence(witness.backup_identity_evidence)
    run.updated_at = now
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _reverify_backup(run: GcRun) -> None:

    if (
        not run.backup_id
        or not run.backup_source_ref
        or not run.backup_provider_ref
        or not run.backup_archive_sha256
        or not run.active_identity_evidence
        or not run.backup_identity_evidence
        or run.backup_provider_ref == _active_provider_ref()
    ):
        raise GcSafetyError("gc_backup_witness_invalid")
    sources = backup_catalogue.list_backup_sources()
    source = next(
        (
            item
            for item in sources
            if item.id == run.backup_id
            and item.source_ref == run.backup_source_ref
            and item.provider_ref == run.backup_provider_ref
            and item.archive_sha256 == run.backup_archive_sha256
            and item.location in {"s3", "opendal:s3"}
        ),
        None,
    )
    if source is None:
        raise GcSafetyError("gc_backup_witness_missing")
    _require_unchanged_identity(run, source)
    try:
        verification = backup_verification.verify_backup(
            run.backup_id, source_ref=run.backup_source_ref
        )
    except _UNREADABLE_BACKUP as exc:
        raise GcSafetyError("gc_backup_witness_invalid") from exc
    if not verification.valid or not verification.app_compatible:
        raise GcSafetyError("gc_backup_witness_invalid")
    _require_unchanged_identity(run, source)


def _require_unchanged_identity(run: GcRun, source: BackupMeta) -> None:
    evidence = source_identity_evidence(source)
    if evidence is None or (
        _serialize_evidence(evidence[0]) != run.active_identity_evidence
        or _serialize_evidence(evidence[1]) != run.backup_identity_evidence
    ):
        raise GcSafetyError("gc_identity_evidence_changed")


@guarded_destructive_operation
def finalize_plan(session: Session, run_id: int) -> GcRun:
    """Finalize one quarantined plan after all evidence is revalidated."""
    from app.modules.library.trash import (
        enqueue_purge_deletions,
        hard_delete_collection,
        hard_delete_document,
        hard_delete_file,
        hard_delete_model,
        hard_delete_multipart,
        hard_delete_printer,
        prepare_purge_deletions,
    )
    from app.modules.storage.storage_deletion import process_storage_delete_intents

    run = session.get(GcRun, run_id)
    if run is None:
        raise GcSafetyError("gc_plan_not_found")
    if run.state != GcRunState.QUARANTINED:
        raise GcSafetyError("gc_plan_not_quarantined")
    if run.quarantine_until is None or _stable_iso(utcnow()) < _stable_iso(
        run.quarantine_until
    ):
        raise GcSafetyError("gc_quarantine_active")
    try:
        items = _revalidate_plan(session, run)
        if get_backend().capabilities.tier is not StorageTier.VERIFIED:
            raise GcSafetyError("gc_verified_storage_required")
        _reverify_backup(run)
        session.expire_all()
        items = _revalidate_plan(session, run)
        if get_backend().capabilities.tier is not StorageTier.VERIFIED:
            raise GcSafetyError("gc_verified_storage_required")
        run.state = GcRunState.FINALIZING
        run.updated_at = utcnow()
        session.add(run)
        session.commit()
        resources = [_resource(session, item) for item in items]
        # Collections last and deepest first: a parent purges once its
        # children and the rows they held are gone.
        resources.sort(
            key=lambda resource: (
                isinstance(resource, Collection),
                -resource.path.count("/") if isinstance(resource, Collection) else 0,
            )
        )
        prepared = prepare_purge_deletions(session, resources)
        for resource in resources:
            if isinstance(resource, Model):
                hard_delete_model(session, resource, prepared_deletions=prepared)
            elif isinstance(resource, MultipartModel):
                hard_delete_multipart(session, resource, prepared_deletions=prepared)
            elif isinstance(resource, Document):
                hard_delete_document(session, resource, prepared_deletions=prepared)
            elif isinstance(resource, File):
                hard_delete_file(session, resource, prepared_deletions=prepared)
            elif isinstance(resource, Collection):
                hard_delete_collection(session, resource, prepared_deletions=prepared)
            elif isinstance(resource, Printer):
                hard_delete_printer(session, resource)
            else:
                assert_never(resource)
        enqueue_purge_deletions(session, prepared)
        session.commit()
    except Exception as exc:
        session.rollback()
        run = session.get(GcRun, run_id)
        if run is not None:
            run.state = GcRunState.BLOCKED
            run.active_slot = None
            run.last_error = str(exc)[:255]
            run.updated_at = utcnow()
            session.add(run)
            session.commit()
        if isinstance(exc, GcSafetyError):
            raise
        raise GcSafetyError("gc_finalization_failed") from exc

    result = process_storage_delete_intents(
        limit=_MAX_KEYS, reclaim_backup=reclaim_receipt
    )
    session.expire_all()
    run = session.get(GcRun, run_id)
    if run is None:
        raise GcSafetyError("gc_plan_not_found")
    if result.blocked:
        run.state = GcRunState.BLOCKED
        run.active_slot = None
        run.last_error = "gc_storage_delete_blocked"
    elif result.pending:
        run.state = GcRunState.FINALIZING
        run.last_error = "gc_storage_delete_pending"
    else:
        run.state = GcRunState.COMPLETED
        run.active_slot = None
        run.completed_at = utcnow()
        run.last_error = None
    run.updated_at = utcnow()
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def abort_plan(session: Session, run_id: int) -> GcRun:
    run = session.get(GcRun, run_id)
    if run is None:
        raise GcSafetyError("gc_plan_not_found")
    if run.state not in {GcRunState.PREVIEW, GcRunState.QUARANTINED}:
        raise GcSafetyError("gc_plan_not_abortable")
    run.state = GcRunState.ABORTED
    run.active_slot = None
    run.updated_at = utcnow()
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _resume_storage_finalization(session: Session, run: GcRun) -> GcRun:
    """Retry the durable storage outbox after catalog deletion committed."""
    from app.modules.storage.storage_deletion import process_storage_delete_intents

    result = process_storage_delete_intents(
        limit=_MAX_KEYS, reclaim_backup=reclaim_receipt
    )
    if result.blocked:
        run.state = GcRunState.BLOCKED
        run.active_slot = None
        run.last_error = "gc_storage_delete_blocked"
    elif result.pending:
        run.state = GcRunState.FINALIZING
        run.last_error = "gc_storage_delete_pending"
    else:
        run.state = GcRunState.COMPLETED
        run.active_slot = None
        run.completed_at = utcnow()
        run.last_error = None
    run.updated_at = utcnow()
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def run_scheduled_gc(retention_days: int | None = None) -> dict[str, int]:
    """Hourly coordinator: preview, wait, and finalize; never approve itself."""
    from app.modules.storage.storage_deletion import process_storage_delete_intents
    from app.runtime.maintenance import restore_in_progress

    if restore_in_progress():
        return {"rows": 0, "orphan_blobs": 0, "gc_candidates": 0}
    # Failed publications have no catalog owner and recover independently of
    # trash retention or a plan awaiting approval. The bounded sweep preserves
    # generation evidence and only reclaims exact, proven creations.
    with get_session_factory().scoped_session() as recovery_session:
        sweep_orphaned_publications(recovery_session, get_backend())
    result = _advance_scheduled_plan(retention_days)
    # Manual purges can leave a bounded batch or a retry behind without a GC plan.
    process_storage_delete_intents(reclaim_backup=reclaim_receipt)
    return result


def _advance_scheduled_plan(retention_days: int | None) -> dict[str, int]:
    effective_retention = (
        int(settings.trash_retention_days) if retention_days is None else retention_days
    )
    if effective_retention < 0:
        return {"rows": 0, "orphan_blobs": 0, "gc_candidates": 0}
    with get_session_factory().scoped_session() as session:
        active = session.exec(
            select(GcRun)
            .where(
                col(GcRun.state).in_(
                    [
                        GcRunState.PREVIEW,
                        GcRunState.QUARANTINED,
                        GcRunState.FINALIZING,
                    ]
                )
            )
            .order_by(col(GcRun.id).asc())
        ).first()
        if active is not None:
            if active.state == GcRunState.FINALIZING:
                resumed = _resume_storage_finalization(session, active)
                return {
                    "rows": (
                        resumed.resource_count
                        if resumed.state == GcRunState.COMPLETED
                        else 0
                    ),
                    "orphan_blobs": 0,
                    "gc_candidates": resumed.resource_count,
                    "gc_plan_id": stored_id(resumed),
                }
            if (
                active.state == GcRunState.QUARANTINED
                and active.quarantine_until is not None
                and _stable_iso(utcnow()) >= _stable_iso(active.quarantine_until)
            ):
                try:
                    finalized = finalize_plan(session, stored_id(active))
                except GcSafetyError:
                    return {
                        "rows": 0,
                        "orphan_blobs": 0,
                        "gc_candidates": active.resource_count,
                        "gc_plan_id": stored_id(active),
                    }
                return {
                    "rows": (
                        finalized.resource_count
                        if finalized.state == GcRunState.COMPLETED
                        else 0
                    ),
                    "orphan_blobs": 0,
                    "gc_candidates": finalized.resource_count,
                    "gc_plan_id": stored_id(finalized),
                }
            return {
                "rows": 0,
                "orphan_blobs": 0,
                "gc_candidates": active.resource_count,
                "gc_plan_id": stored_id(active),
            }
        run = create_plan(
            session,
            retention_days=effective_retention,
            requested_by=None,
            scheduled=True,
        )
        if run.resource_count == 0:
            run.state = GcRunState.COMPLETED
            run.active_slot = None
            run.completed_at = utcnow()
            run.updated_at = utcnow()
            session.add(run)
            session.commit()
        return {
            "rows": 0,
            "orphan_blobs": 0,
            "gc_candidates": run.resource_count,
            "gc_plan_id": stored_id(run),
        }
