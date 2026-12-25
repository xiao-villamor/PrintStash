"""Trash lifecycle for the library — the single owner of soft-delete semantics.

Soft-delete → restore → expiry → hard delete (rows + explicitly owned blobs)
all live here. Query-side filtering uses ``app.db.scopes.live/trashed``.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

from sqlalchemy import Integer, any_, false, func, literal, or_, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, col, delete, select

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    ArtifactMaterialRequirement,
    Collection,
    CollectionPermission,
    CollectionTagLink,
    Document,
    ExternalLibrary,
    ExternalLibraryTombstone,
    File,
    FilePlate,
    FileTagLink,
    FileType,
    InboxItem,
    InboxItemState,
    Metadata,
    Model,
    ModelProvenanceSource,
    ModelSourceCover,
    ModelStar,
    MultipartModel,
    MultipartModelChoice,
    MultipartPart,
    NotificationDelivery,
    OwnedStorageObject,
    PrintBatch,
    Printer,
    PrinterFile,
    PrinterMaintenanceLog,
    PrinterMaintenanceWindow,
    PrinterMaterialSlot,
    PrinterPermission,
    PrinterTool,
    PrintJob,
    PrintJobSpool,
    PrintJobState,
    PrintSpoolRole,
    ShareLink,
    SpoolReservationAttempt,
    StockAttemptState,
    StockReason,
    StorageObjectState,
    Tag,
    User,
    VaultAuditFinding,
    VaultAuditFindingState,
)
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.db.projections import content_changed
from app.db.scopes import live, trashed
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.library import collection_covers, part_options
from app.modules.library.restore_destination import restore_destination
from app.modules.printing import (
    dispatch_leases,
    production_attempts,
    spool_consumption,
)
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.expenses import late_material
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StorageBackend,
    StorageTier,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import (
    PreparedOwnedDeletion,
    enqueue_prevalidated_receipt,
    prepare_owned_key_deletion,
    process_storage_delete_intents,
    record_legacy_blocked_intent,
    retire_prepared_owned_object,
)
from app.modules.storage.storage_ownership import (
    UnsafeStorageDeleteError,
    provider_ref_for_backend,
    require_owned_key,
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


class PurgeConflictError(UnsafeStorageDeleteError):
    """The resource cannot be purged in its current state."""


class StockPurgeConflictError(PurgeConflictError):
    """Removal would break the recovery path for an open stock commitment."""

    def __init__(self) -> None:
        super().__init__(StockReason.ACCOUNTING_PENDING.value)


class SourceFileLifecycleError(ValueError):
    """A file cannot use the managed source Artifact lifecycle."""


def _require_managed_source(file_row: File) -> None:
    if file_row.file_type == FileType.GCODE:
        raise SourceFileLifecycleError("source_file_required")
    if file_row.is_external:
        raise SourceFileLifecycleError("linked_source_protected")


def fence_revision_capture(session: Session, file_row: File) -> None:
    """Lock a G-code Revision before the write that makes it unavailable.

    Capture reads the File with KEY SHARE, which a non-key UPDATE such as a
    soft delete does not block. On PostgreSQL a KEY SHARE read that then queues
    behind a later FOR UPDATE on that row still returns the row as it was before
    the update, so capture would pin the trashed Revision after the review below
    walked its pending attempts. Taking FOR UPDATE before any write makes
    capture wait and then read the trashed row. SQLite callers already hold the
    writer reservation, so the lock is a no-op there.
    """
    if file_row.file_type != FileType.GCODE:
        return
    assert file_row.id is not None
    session.exec(select(File.id).where(File.id == file_row.id).with_for_update())


def review_unavailable_revision(session: Session, file_row: File) -> None:
    if file_row.file_type != FileType.GCODE:
        return
    assert file_row.id is not None
    # The caller has reserved the SQLite writer. On PostgreSQL the caller took
    # the exclusive File lock (fence_revision_capture) before its write; this
    # relock reads the Revision's hash and keeps capture out while attempts lock.
    revision_sha256 = session.exec(
        select(File.sha256).where(File.id == file_row.id).with_for_update()
    ).one_or_none()
    if revision_sha256 is not None:
        late_material.revision_unavailable(
            session,
            file_row.id,
            revision_sha256,
            request=settlement_jobs.request,
        )


def soft_delete_source_file(
    session: Session, model: Model, file_row: File, actor: User
) -> None:
    """Trash one managed source without changing the Model or its Revisions."""
    _require_managed_source(file_row)
    now = utcnow()
    file_row.deleted_at = now
    file_row.deleted_by = actor.id
    if model.thumbnail_file_id == file_row.id:
        model.thumbnail_file_id = None
        model.thumbnail_path = None
    model.updated_at = now
    session.add(file_row)
    session.add(model)
    content_changed(session, "model", [model.id])
    session.commit()


def restore_source_file(session: Session, model: Model, file_row: File) -> None:
    """Restore a source while keeping purge ownership and tombstone guards."""
    _require_managed_source(file_row)
    restore_resource(session, file_row, commit=False)
    model.updated_at = utcnow()
    session.add(model)
    session.commit()


class StorageRiskConfirmationRequired(UnsafeStorageDeleteError):
    """A non-Verified backend requires one-shot destructive confirmation."""

    def __init__(self, operation: str) -> None:
        self.tier = get_backend().capabilities.tier
        self.operation = operation
        super().__init__("storage_risk_confirmation_required")

    @property
    def detail(self) -> dict[str, str]:
        return {
            "code": "storage_risk_confirmation_required",
            "tier": self.tier.value,
            "operation": self.operation,
            "required_confirmation": "confirm_storage_risk=true",
        }


def _require_storage_risk(
    *, operation: str, storage_backed: bool, confirmed: bool
) -> None:
    if (
        storage_backed
        and get_backend().capabilities.tier is not StorageTier.VERIFIED
        and not confirmed
    ):
        raise StorageRiskConfirmationRequired(operation)


def _require_destructive_maintenance_safe(session: Session) -> None:
    unsafe = session.exec(
        select(VaultAuditFinding.id).where(
            VaultAuditFinding.code == "managed_storage_namespace_escape",
            VaultAuditFinding.state == VaultAuditFindingState.OPEN,
        )
    ).first()
    if unsafe is not None:
        raise UnsafeStorageDeleteError("storage_cleanup_blocked")


def _claim_purge(session: Session, resource) -> str:
    if resource.id is None:
        raise PurgeConflictError("storage_cleanup_blocked")
    token = uuid.uuid4().hex
    statement = (
        update(type(resource))
        .where(
            type(resource).id == resource.id,
            type(resource).deleted_at == resource.deleted_at,
            type(resource).purge_token == None,  # noqa: E711
        )
        .values(purge_token=token)
        .returning(type(resource).id)
    )
    if session.execute(statement).scalar_one_or_none() is None:
        raise PurgeConflictError("storage_cleanup_blocked")
    resource.purge_token = token
    return token


def _stock_safe_job_scope(
    session: Session, scope: ColumnElement[bool], *, lock_unbound: bool = False
) -> ColumnElement[bool]:
    """Check bound jobs under the same row lock as dispatch and resolution."""
    begin_write(session, immediate=True)
    job_id = col(PrintJob.id)
    target = col(PrintJob.spool_selection_target)
    jobs = select(job_id).where(scope)
    if not lock_unbound:
        jobs = jobs.where(target.is_not(None))
    locked = session.exec(jobs.order_by(job_id).with_for_update()).all()
    checked = (
        job_id == any_(literal(locked, ARRAY(Integer)))
        if lock_unbound
        else job_id.in_(locked)
    )
    if locked:
        open_attempt = (
            select(col(SpoolReservationAttempt.id))
            .where(
                SpoolReservationAttempt.job_id == job_id,
                col(SpoolReservationAttempt.state).in_(
                    (StockAttemptState.CLAIMED, StockAttemptState.COMMAND_PENDING)
                ),
            )
            .exists()
        )
        planned_spool = (
            select(col(PrintJobSpool.print_job_id))
            .where(
                PrintJobSpool.print_job_id == job_id,
                PrintJobSpool.role == PrintSpoolRole.PLANNED,
            )
            .exists()
        )
        # Match the legacy execution states held by stock allocation. These
        # jobs have only their plan and live execution links for recovery.
        possibly_printing = (
            col(PrintJob.state).in_(
                (PrintJobState.STARTED, PrintJobState.PRINTING, PrintJobState.PAUSED)
            )
            | (col(PrintJob.error) == DISPATCH_OUTCOME_UNKNOWN)
            | (
                (col(PrintJob.state) == PrintJobState.UPLOADING)
                & col(PrintJob.start_requested_at).is_not(None)
            )
        )
        blocker = session.exec(
            select(job_id)
            .where(
                checked,
                target.is_not(None),
                or_(open_attempt, planned_spool & possibly_printing),
            )
            .limit(1)
        ).first()
        if blocker is not None:
            raise StockPurgeConflictError()
    return checked if lock_unbound else scope & (target.is_(None) | checked)


def _fence_postgres_purge(
    session: Session,
    *,
    file_ids: list[int],
    model_ids: list[int],
    printer_ids: list[int],
) -> ColumnElement[bool] | None:
    if not (file_ids or model_ids or printer_ids) or (
        session.get_bind().dialect.name != "postgresql"
    ):
        return None
    owner_scopes: list[ColumnElement[bool]] = []
    if file_ids:
        owner_scopes.append(col(PrintJob.file_id).in_(file_ids))
    if printer_ids:
        owner_scopes.append(col(PrintJob.printer_id).in_(printer_ids))
        # Match printer -> job order in dispatch and observation.
        session.exec(
            select(col(Printer.id))
            .where(col(Printer.id).in_(printer_ids))
            .order_by(col(Printer.id))
            .with_for_update(key_share=True)
        ).all()
    scope = or_(*owner_scopes) if owner_scopes else None
    checked = (
        _stock_safe_job_scope(session, scope, lock_unbound=True)
        if scope is not None
        else false()
    )
    # Observers take job locks before the File's KEY SHARE. Admissions take
    # owner FK locks before the browse trigger, so fence those owners before
    # claiming a purge token or issuing any trigger-taking DML. Do this for
    # the whole batch because the trigger lock lasts until commit.
    for owner, ids in ((File, file_ids), (Model, model_ids), (Printer, printer_ids)):
        if ids:
            owner_id = col(owner.id)
            # A revision editor can already hold Model while it waits for
            # File. A mixed purge can similarly race an admission holding a
            # printer FK. Once File locks are held, yield on a contended
            # secondary owner instead of taking the opposing wait.
            found = session.exec(
                select(owner_id)
                .where(owner_id.in_(ids))
                .order_by(owner_id)
                .with_for_update(skip_locked=bool(file_ids) and owner is not File)
            ).all()
            if len(found) != len(set(ids)):
                raise PurgeConflictError("storage_cleanup_blocked")

    # Each READ COMMITTED statement sees admissions that finished during the
    # fence. A late job could already be locked by an observer waiting for
    # the File, so leave it attached and exit without taking another job lock.
    if scope is not None:
        target = col(PrintJob.spool_selection_target)
        late = session.exec(
            select(col(PrintJob.id), target)
            .where(scope, ~checked)
            .order_by(target.is_(None))
            .limit(1)
        ).first()
        if late is not None:
            if late[1] is not None:
                raise StockPurgeConflictError()
            raise PurgeConflictError("storage_cleanup_blocked")
    if (
        model_ids
        and session.exec(
            select(col(File.id))
            .where(col(File.model_id).in_(model_ids), col(File.id).not_in(file_ids))
            .limit(1)
        ).first()
        is not None
    ):
        # A newly attached File has no storage preflight for this transaction.
        raise PurgeConflictError("storage_cleanup_blocked")
    return checked


def guard_print_history_removal(session: Session, resource: PrintJob | Printer) -> None:
    """Protect the raw admin delete and job-hide entry points."""
    if isinstance(resource, Printer):
        begin_write(session, immediate=True)
        assert resource.id is not None
        production_attempts.lock_printer(session, resource.id)
        scope = col(PrintJob.printer_id) == resource.id
    else:
        scope = col(PrintJob.id) == resource.id
    _stock_safe_job_scope(session, scope)


def _verify_destructive_access(backend: StorageBackend, keys: list[str]) -> None:
    """Keep provider probe failures inside the destructive-operation contract."""
    try:
        backend.verify_destructive_access(keys)
    except Exception as exc:
        raise UnsafeStorageDeleteError("storage_delete_access_unverified") from exc


def _preflight_primary_keys(
    session: Session, keys: Iterable[str], *, allow_unverified: bool = False
) -> None:
    backend = get_backend()
    exact_keys = list(dict.fromkeys(keys))
    if not exact_keys:
        return
    # Abort read-only/permission failures before deleting the first byte.
    _verify_destructive_access(backend, exact_keys)
    for key in exact_keys:
        if not allow_unverified:
            require_owned_key(session, backend, key)


@dataclass(frozen=True)
class _VerifiedPurgeDeletion:
    receipt: CreationReceipt
    sha256: str
    resource_id: int


@dataclass(frozen=True)
class _LegacyPurgeDeletion:
    key: str
    size_bytes: int
    sha256: str
    resource_id: int


PurgeDeletion = PreparedOwnedDeletion | _VerifiedPurgeDeletion | _LegacyPurgeDeletion


@dataclass(frozen=True)
class PreparedPurge:
    deletions: list[PurgeDeletion]
    job_scope: ColumnElement[bool] | None
    files: tuple[File, ...]


def _prepare_primary_artifact(
    session: Session, file_row: File, *, allow_unverified: bool
) -> PurgeDeletion:
    backend = get_backend()
    _verify_destructive_access(backend, [file_row.path])
    prepared = prepare_owned_key_deletion(
        session,
        backend,
        file_row.path,
        resource_kind="file",
        resource_id=file_row.id,
        allow_unverified=allow_unverified,
    )
    if prepared is not None:
        return prepared
    if file_row.id is None:
        raise UnsafeStorageDeleteError("storage_ownership_unverified")
    if allow_unverified:
        return _LegacyPurgeDeletion(
            file_row.path, file_row.size_bytes, file_row.sha256, file_row.id
        )
    namespace = backend.namespace_for(file_row.path)
    current_ref = provider_ref_for_backend(backend, namespace=namespace)
    existing = session.exec(
        select(OwnedStorageObject.id).where(
            OwnedStorageObject.backend == backend.backend_name,
            OwnedStorageObject.namespace == namespace,
            OwnedStorageObject.key == file_row.path,
            OwnedStorageObject.provider_ref == current_ref,
            OwnedStorageObject.state == StorageObjectState.COMMITTED,
        )
    ).first()
    if existing is not None:
        raise UnsafeStorageDeleteError("storage_object_no_longer_matches_receipt")
    try:
        receipt = backend.adopt_existing(
            file_row.path,
            expected_size=file_row.size_bytes,
            expected_sha256=file_row.sha256,
        )
    except Exception as exc:
        raise UnsafeStorageDeleteError("storage_ownership_unverified") from exc
    if receipt.backend == "local" and receipt.provider_ref is None:
        # Local adoption has already verified the physical object. Bind that
        # proof to this installation before handing it to durable deletion.
        receipt = replace(receipt, provider_ref=current_ref)
    if (
        receipt.backend != backend.backend_name
        or receipt.namespace != namespace
        or receipt.key != file_row.path
        or receipt.provider_ref != current_ref
    ):
        raise UnsafeStorageDeleteError("storage_ownership_unverified")
    return _VerifiedPurgeDeletion(receipt, file_row.sha256, file_row.id)


def prepare_purge_deletions(
    session: Session,
    resources: Iterable[
        Model | File | Document | Collection | Printer | MultipartModel
    ],
    *,
    confirm_storage_risk: bool = False,
) -> PreparedPurge:
    """Verify storage and fence all owners before the batch begins writing."""
    backend = get_backend()
    resources = list(resources)
    files: dict[int, File] = {}
    keys: list[tuple[str, bool, str, int]] = []
    for resource in resources:
        if resource.id is None:
            continue
        if isinstance(resource, Model):
            if resource.cover_filename is not None:
                keys.append(
                    (
                        backend.model_cover_key(resource.id, resource.cover_filename),
                        True,
                        "model_cover",
                        resource.id,
                    )
                )
            for file_row in session.exec(
                select(File).where(File.model_id == resource.id)
            ).all():
                if file_row.id is not None:
                    files[file_row.id] = file_row
            covers = session.exec(
                select(ModelSourceCover)
                .join(ModelProvenanceSource)
                .where(ModelProvenanceSource.model_id == resource.id)
            ).all()
            keys.extend(
                (cover.storage_key, True, "model_source_cover", cover.id)
                for cover in covers
                if cover.id is not None
            )
            resources.extend(
                session.exec(select(Document).where(Document.model_id == resource.id))
            )
        elif isinstance(resource, MultipartModel):
            if resource.cover_filename:
                keys.append(
                    (
                        backend.multipart_model_cover_key(
                            resource.id, resource.cover_filename
                        ),
                        True,
                        "multipart_model_cover",
                        resource.id,
                    )
                )
        elif isinstance(resource, File):
            files[resource.id] = resource
        elif isinstance(resource, Document):
            if resource.filename:
                keys.append(
                    (
                        backend.document_file_key(resource.id, resource.filename),
                        True,
                        "document",
                        resource.id,
                    )
                )
            keys.extend(
                (
                    backend.document_image_key(resource.id, name),
                    False,
                    "document_image",
                    resource.id,
                )
                for identifier, name in _DOCUMENT_IMAGE_RE.findall(resource.body or "")
                if int(identifier) == resource.id
            )
        elif isinstance(resource, Collection):
            names = {
                name
                for identifier, name in _COLLECTION_IMAGE_RE.findall(
                    resource.readme or ""
                )
                if int(identifier) == resource.id
            }
            cover = collection_covers.image_filename(resource)
            if cover is not None:
                names.add(cover)
            keys.extend(
                (
                    backend.collection_image_key(resource.id, name),
                    False,
                    "collection_image",
                    resource.id,
                )
                for name in sorted(names)
            )
        elif isinstance(resource, Printer):
            # Printer inventory names remote files; it owns no Vault bytes.
            continue
        else:
            raise ValueError("purge_resource_unsupported")
    prepared: list[PurgeDeletion] = []
    for identifier, file_row in files.items():
        if not file_row.is_external:
            prepared.append(
                _prepare_primary_artifact(
                    session, file_row, allow_unverified=confirm_storage_risk
                )
            )
        current = file_row.thumbnail_path or backend.thumbnail_key(identifier)
        keys.extend(
            (key, False, kind, identifier)
            for key, kind in (
                (current, "file_thumbnail"),
                (backend.thumbnail_key(identifier), "file_thumbnail_legacy_webp"),
                (backend.legacy_thumbnail_key(identifier), "file_thumbnail_legacy"),
            )
        )
        keys.extend(
            (key, False, "artifact_derivative", identifier)
            for key in session.exec(
                select(ArtifactDerivative.storage_key).where(
                    ArtifactDerivative.file_id == identifier,
                    col(ArtifactDerivative.storage_key).is_not(None),
                )
            ).all()
            if key
        )
        shared_owner = session.exec(
            select(File.id).where(
                col(File.id).not_in(list(files)), File.sha256 == file_row.sha256
            )
        ).first()
        if shared_owner is None and file_row.sha256:
            keys.append(
                (backend.stl_cache_key(file_row.sha256), False, "stl_cache", identifier)
            )
    seen = {
        value.receipt.key if not isinstance(value, _LegacyPurgeDeletion) else value.key
        for value in prepared
    }
    for key, required, kind, resource_id in keys:
        if key in seen:
            continue
        seen.add(key)
        if required:
            _verify_destructive_access(backend, [key])
        value = prepare_owned_key_deletion(
            session,
            backend,
            key,
            required_proof=required,
            resource_kind=kind,
            resource_id=resource_id,
            allow_unverified=confirm_storage_risk
            and (
                kind not in {"multipart_model_cover", "model_cover"}
                or backend.capabilities.tier is not StorageTier.VERIFIED
            ),
        )
        if value is not None:
            prepared.append(value)
    owners = _fence_postgres_purge(
        session,
        file_ids=list(files),
        model_ids=[
            item.id
            for item in resources
            if isinstance(item, Model) and item.id is not None
        ],
        printer_ids=[
            item.id
            for item in resources
            if isinstance(item, Printer) and item.id is not None
        ],
    )
    return PreparedPurge(prepared, owners, tuple(files.values()))


def enqueue_purge_deletions(
    session: Session, prepared: PreparedPurge
) -> tuple[int, ...]:
    """Flush all logical removal before attaching sorted SQL-only retirement."""
    session.flush()
    backend = get_backend()

    def key(value: PurgeDeletion):
        if isinstance(value, _LegacyPurgeDeletion):
            return backend.backend_name, backend.namespace_for(value.key), value.key
        return value.receipt.backend, value.receipt.namespace, value.receipt.key

    intent_ids: set[int] = set()
    for value in sorted(prepared.deletions, key=key):
        if isinstance(value, _LegacyPurgeDeletion):
            intent = record_legacy_blocked_intent(
                session,
                backend,
                key=value.key,
                size_bytes=value.size_bytes,
                sha256=value.sha256,
                object_kind="legacy_artifact",
                resource_id=value.resource_id,
            )
        elif isinstance(value, _VerifiedPurgeDeletion):
            intent = enqueue_prevalidated_receipt(
                session,
                value.receipt,
                object_kind="legacy_artifact",
                sha256=value.sha256,
                resource_kind="file",
                resource_id=value.resource_id,
            )
        else:
            intent = retire_prepared_owned_object(
                session,
                value,
                required_proof=value.resource_kind
                in {"file", "document", "model_source_cover"},
            )
        if intent is not None:
            assert intent.id is not None
            intent_ids.add(intent.id)
    return tuple(sorted(intent_ids))


def trash_expires_at(
    deleted_at: datetime | None, retention_days: int
) -> datetime | None:
    if deleted_at is None or retention_days < 0:
        return None
    return deleted_at + timedelta(days=retention_days)


def soft_delete_model(session: Session, model: Model) -> None:
    """Move a model to the trash."""
    model.deleted_at = utcnow()
    model.updated_at = utcnow()
    _record_model_tombstones(session, model)
    session.add(model)
    content_changed(session, "model", [model.id])
    session.commit()


def soft_delete_models(session: Session, models: Iterable[Model]) -> None:
    """Move several models to the trash without committing.

    Caller is responsible for the single ``session.commit()`` so a batch is
    persisted atomically.
    """
    now = utcnow()
    changed_ids = []
    for model in models:
        model.deleted_at = now
        model.updated_at = now
        _record_model_tombstones(session, model)
        session.add(model)
        changed_ids.append(model.id)
    content_changed(session, "model", changed_ids)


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


def _record_model_tombstones(session: Session, model: Model) -> None:
    if model.id is None:
        return
    for file_row in session.exec(select(File).where(File.model_id == model.id)).all():
        record_source_tombstone(session, file_row, "model_trashed")


def _clear_model_tombstones(session: Session, model: Model) -> None:
    if model.id is None:
        return
    now = utcnow()
    for file_row in session.exec(select(File).where(File.model_id == model.id)).all():
        _clear_file_tombstone(session, file_row, now=now)


def _clear_file_tombstone(
    session: Session, file_row: File, *, now: datetime | None = None
) -> None:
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
        tombstone.cleared_at = now or utcnow()
        session.add(tombstone)


def _lock_trashed_revision(session: Session, revision: File) -> File:
    begin_write(session, immediate=True)
    parent = session.exec(
        select(Model.id).where(Model.id == revision.model_id).with_for_update()
    ).one_or_none()
    if parent is None:
        raise PurgeConflictError("storage_cleanup_blocked")
    current = session.get(
        File, revision.id, populate_existing=True, with_for_update=True
    )
    if current is None or current.model_id != parent:
        raise PurgeConflictError("storage_cleanup_blocked")
    return current


def _has_recommended_revision(session: Session, model_id: int) -> bool:
    return (
        session.exec(
            select(File.id)
            .where(
                File.model_id == model_id,
                File.file_type == FileType.GCODE,
                live(File),
                col(File.is_recommended).is_(True),
            )
            .limit(1)
        ).first()
        is not None
    )


def restore_resource(session: Session, resource, *, commit: bool = True) -> None:
    """Restore one soft-deleted row unless a purge already owns it.

    Once ``purge_token`` is set, storage deletion may already have crossed the
    database boundary. Restoring that row would expose an object whose bytes can
    disappear underneath it, so every restore entrypoint shares this guard.
    """
    if isinstance(resource, File) and resource.file_type == FileType.GCODE:
        resource = _lock_trashed_revision(session, resource)
    if resource.deleted_at is None:
        return
    if getattr(resource, "purge_token", None) is not None:
        raise PurgeConflictError("storage_cleanup_blocked")
    if isinstance(resource, Model):
        _clear_model_tombstones(session, resource)
    elif isinstance(resource, File):
        if resource.file_type == FileType.GCODE:
            resource.is_recommended = not _has_recommended_revision(
                session, resource.model_id
            )
        _clear_file_tombstone(session, resource)
    if isinstance(resource, (Model, MultipartModel, Document)):
        resource.collection_id = restore_destination(session, resource)
    resource.deleted_at = None
    if hasattr(resource, "deleted_by"):
        resource.deleted_by = None
    if hasattr(resource, "updated_at"):
        resource.updated_at = utcnow()
    session.add(resource)
    if isinstance(resource, File):
        content_changed(session, "model", [resource.model_id])
    elif isinstance(resource, MultipartModel):
        content_changed(session, "multipart_model", [resource.id])
    elif isinstance(resource, (Model, Collection, Document)):
        content_changed(session, type(resource).__name__.lower(), [resource.id])
    if commit:
        session.commit()


def soft_delete_multipart(
    session: Session, aggregate: MultipartModel, actor: User
) -> None:
    """Trash the grouping without changing its Models, guides or owned cover."""
    aggregate.deleted_at = utcnow()
    aggregate.deleted_by = actor.id
    aggregate.updated_at = aggregate.deleted_at
    aggregate.edit_version += 1
    session.add(aggregate)
    content_changed(session, "multipart_model", [aggregate.id])
    session.commit()


@guarded_destructive_operation
def hard_delete_multipart(
    session: Session,
    aggregate: MultipartModel,
    *,
    confirm_storage_risk: bool = False,
    prepared_deletions: PreparedPurge | None = None,
) -> tuple[int, ...]:
    """Purge only the grouping and its owned cover; guides detach via their FK."""
    if aggregate.deleted_at is None:
        raise PurgeConflictError("multipart_model_not_in_trash")
    _require_storage_risk(
        operation="purge_multipart",
        storage_backed=bool(aggregate.cover_filename),
        confirmed=confirm_storage_risk,
    )
    own_deletions = prepared_deletions is None
    deletions = (
        prepare_purge_deletions(
            session, [aggregate], confirm_storage_risk=confirm_storage_risk
        )
        if own_deletions
        else prepared_deletions
    )
    assert deletions is not None
    _require_destructive_maintenance_safe(session)
    _claim_purge(session, aggregate)
    session.delete(aggregate)
    content_changed(session, "multipart_model", [aggregate.id])
    if own_deletions:
        return enqueue_purge_deletions(session, deletions)
    return ()


def restore_model(session: Session, model: Model) -> None:
    """Bring a model back from the trash. No-op when it is live."""
    restore_resource(session, model)


@guarded_destructive_operation
def hard_delete_file(
    session: Session,
    file_row: File,
    *,
    maintain_revision_invariant: bool = True,
    ownership_preflighted: bool = False,
    purge_claimed_by_parent: bool = False,
    confirm_storage_risk: bool = False,
    prepared_deletions: PreparedPurge | list[PurgeDeletion] | None = None,
    _checked_job_scope: ColumnElement[bool] | None = None,
) -> None:
    """Permanently remove one Artifact and every vault-owned dependent.

    Linked external bytes belong to the user and are never deleted. The caller
    owns the surrounding transaction and commit.
    """
    if file_row.id is None:
        return
    if not purge_claimed_by_parent:
        _require_storage_risk(
            operation="purge_file",
            storage_backed=True,
            confirmed=confirm_storage_risk,
        )
    own_deletions = prepared_deletions is None
    if prepared_deletions is None:
        deletions = prepare_purge_deletions(
            session, [file_row], confirm_storage_risk=confirm_storage_risk
        )
    elif isinstance(prepared_deletions, list):
        # A caller can own the storage preflight and outbox independently.
        checked = _fence_postgres_purge(
            session, file_ids=[file_row.id], model_ids=[], printer_ids=[]
        )
        deletions = PreparedPurge(prepared_deletions, checked, (file_row,))
    else:
        deletions = prepared_deletions
    _require_destructive_maintenance_safe(session)
    if not purge_claimed_by_parent:
        _claim_purge(session, file_row)

    file_id = int(file_row.id)
    model = session.get(Model, file_row.model_id)
    if model is not None and model.thumbnail_file_id == file_id:
        model.thumbnail_file_id = None
        model.thumbnail_path = None
        model.updated_at = utcnow()
        session.add(model)

    if (
        maintain_revision_invariant
        and file_row.file_type == FileType.GCODE
        and file_row.deleted_at is None
    ):
        session.refresh(file_row, attribute_names=["is_recommended"])
        if file_row.is_recommended:
            file_row.is_recommended = False
            session.flush()
        replacement = session.exec(
            select(File)
            .where(
                File.model_id == file_row.model_id,
                File.id != file_id,
                File.file_type == FileType.GCODE,
                live(File),
            )
            .order_by(col(File.is_recommended).desc(), col(File.version).desc())
            .limit(1)
            .execution_options(populate_existing=True)
        ).first()
        if replacement is not None and not replacement.is_recommended:
            replacement.is_recommended = True
            session.add(replacement)

    file_jobs = col(PrintJob.file_id) == file_id
    checked = (
        _checked_job_scope if _checked_job_scope is not None else deletions.job_scope
    )
    job_scope = (
        _stock_safe_job_scope(session, file_jobs)
        if checked is None
        else file_jobs & checked
    )
    if not dispatch_leases.release_for_purge(session, job_scope):
        raise PurgeConflictError("storage_cleanup_blocked")
    # Every table with a NOT NULL foreign key to this row, or the delete is refused.
    # `foreign_keys=ON` is a production pragma and these are all `RESTRICT`, so a
    # child left behind is a failed purge rather than a dangling id — and the two
    # rows the ownership ledger cares about are already gone by this point.
    session.exec(delete(PrinterFile).where(col(PrinterFile.file_id) == file_id))
    part_options.remove_file_from_groups(session, file_id)
    session.exec(delete(FileTagLink).where(col(FileTagLink.file_id) == file_id))
    session.exec(delete(PrintJob).where(job_scope))
    # The PostgreSQL preflight fenced observation before any destructive DML.
    review_unavailable_revision(session, file_row)
    # The job FK clears receipt references in this write. Remove only
    # unclosed observations after deletion, including any that raced it.
    spool_consumption.discard_orphaned_starts(session)
    session.exec(delete(Metadata).where(col(Metadata.file_id) == file_id))
    session.exec(delete(PrintBatch).where(col(PrintBatch.file_id) == file_id))
    session.exec(
        delete(ArtifactMaterialRequirement).where(
            col(ArtifactMaterialRequirement.file_id) == file_id
        )
    )
    session.exec(delete(FilePlate).where(col(FilePlate.file_id) == file_id))
    session.delete(file_row)
    content_changed(session, "model", [file_row.model_id])

    if own_deletions:
        enqueue_purge_deletions(session, deletions)


@guarded_destructive_operation
def hard_delete_printer(session: Session, printer: Printer) -> None:
    """Purge an expired printer's configuration while retaining event history.

    The conditional write locks the exact deletion snapshot until the caller
    commits. A concurrent restore wins before this claim or waits until the
    deletion completes; it cannot silently turn a live printer into a purge.
    No command is sent to the physical printer and no Artifact bytes are owned
    by these inventory rows.
    """
    if printer.id is None or printer.deleted_at is None:
        raise PurgeConflictError("storage_cleanup_blocked")
    _require_destructive_maintenance_safe(session)
    printer_jobs = col(PrintJob.printer_id) == printer.id
    checked = _fence_postgres_purge(
        session, file_ids=[], model_ids=[], printer_ids=[printer.id]
    )
    claimed = session.execute(
        update(Printer)
        .where(
            col(Printer.id) == printer.id, col(Printer.deleted_at) == printer.deleted_at
        )
        .values(deleted_at=printer.deleted_at)
        .execution_options(synchronize_session=False)
        .returning(col(Printer.id))
    ).scalar_one_or_none()
    if claimed is None:
        raise PurgeConflictError("storage_cleanup_blocked")
    job_scope = (
        _stock_safe_job_scope(session, printer_jobs)
        if checked is None
        else printer_jobs & checked
    )
    if not dispatch_leases.release_for_purge(session, job_scope):
        raise PurgeConflictError("storage_cleanup_blocked")
    spool_consumption.discard_starts(session, job_scope)
    session.exec(
        update(PrintJob)
        .where(job_scope)
        .values(
            printer_id=None,
            printer_name=func.coalesce(PrintJob.printer_name, printer.name),
        )
    )
    session.exec(
        update(NotificationDelivery)
        .where(col(NotificationDelivery.printer_id) == printer.id)
        .values(printer_id=None)
    )
    for child in (
        PrinterTool,
        PrinterMaterialSlot,
        PrinterPermission,
        PrinterMaintenanceWindow,
        PrinterMaintenanceLog,
        PrinterFile,
    ):
        session.exec(delete(child).where(col(child.printer_id) == printer.id))
    session.delete(printer)


def _document_has_storage(document: Document) -> bool:
    return bool(document.filename) or bool(
        _DOCUMENT_IMAGE_RE.search(document.body or "")
    )


@guarded_destructive_operation
def hard_delete_document(
    session: Session,
    document: Document,
    *,
    ownership_preflighted: bool = False,
    confirm_storage_risk: bool = False,
    prepared_deletions: PreparedPurge | None = None,
) -> None:
    """Permanently remove a Document row and every vault-owned blob."""
    if document.id is None:
        return
    _require_storage_risk(
        operation="purge_document",
        storage_backed=_document_has_storage(document),
        confirmed=confirm_storage_risk,
    )
    own_deletions = prepared_deletions is None
    deletions = (
        prepare_purge_deletions(
            session, [document], confirm_storage_risk=confirm_storage_risk
        )
        if own_deletions
        else prepared_deletions
    )
    assert deletions is not None
    _require_destructive_maintenance_safe(session)
    _claim_purge(session, document)
    session.delete(document)
    content_changed(session, "document", [document.id])

    if own_deletions:
        enqueue_purge_deletions(session, deletions)


def restore_document(session: Session, document: Document) -> None:
    restore_resource(session, document, commit=False)


# A Pending Import in one of these states never writes to its target again.
# Retry of a failed or completed one checks its target afresh and finds none.
_FINISHED_IMPORT_STATES = (
    InboxItemState.COMPLETED,
    InboxItemState.FAILED,
    InboxItemState.DISMISSED,
)


def collection_purge_blocker(
    session: Session, collection_id: int, *, purging: Iterable[int] = ()
) -> str | None:
    """Why the Collection cannot be purged, or None when nothing live needs it.

    Every foreign key to ``collections.id`` is either cleared by
    ``hard_delete_collection`` or named here. A child collection blocks unless
    it is in *purging*, the set the caller removes first. Live models,
    multipart sets and documents block rather than lose their place, as do an
    import still writing into the collection and an External Library that
    files into it.
    """
    purging = set(purging)
    children = session.exec(
        select(Collection.id).where(col(Collection.parent_id) == collection_id)
    ).all()
    if any(child not in purging for child in children):
        return "collection_has_children"
    if (
        session.exec(
            select(Model.id).where(Model.collection_id == collection_id, live(Model))
        ).first()
        is not None
        or session.exec(
            select(MultipartModel.id).where(
                MultipartModel.collection_id == collection_id, live(MultipartModel)
            )
        ).first()
        is not None
    ):
        return "collection_has_models"
    if (
        session.exec(
            select(Document.id).where(
                Document.collection_id == collection_id, live(Document)
            )
        ).first()
        is not None
    ):
        return "collection_has_documents"
    if (
        session.exec(
            select(InboxItem.id).where(
                InboxItem.target_collection_id == collection_id,
                col(InboxItem.state).not_in(_FINISHED_IMPORT_STATES),
            )
        ).first()
        is not None
    ):
        return "collection_has_active_imports"
    if (
        session.exec(
            select(ExternalLibrary.id).where(
                ExternalLibrary.target_collection_id == collection_id
            )
        ).first()
        is not None
    ):
        return "collection_used_by_external_library"
    return None


def _release_collection_references(session: Session, collection_id: int) -> None:
    """Detach the rows that may outlive the Collection, as recursive trash does.

    A trashed Model, multipart set or document restored later lands at the
    library root. Finished imports keep their history without a destination.
    Grants and tag links mean nothing once the Collection is gone.
    """
    for table in (Model, MultipartModel, Document):
        session.execute(
            update(table)
            .where(col(table.collection_id) == collection_id, trashed(table))
            .values(collection_id=None)
            .execution_options(synchronize_session="fetch")
        )
    session.execute(
        update(InboxItem)
        .where(
            col(InboxItem.target_collection_id) == collection_id,
            col(InboxItem.state).in_(_FINISHED_IMPORT_STATES),
        )
        .values(target_collection_id=None)
        .execution_options(synchronize_session="fetch")
    )
    session.exec(
        delete(CollectionPermission).where(
            col(CollectionPermission.collection_id) == collection_id
        )
    )
    session.exec(
        delete(CollectionTagLink).where(
            col(CollectionTagLink.collection_id) == collection_id
        )
    )


def trashed_collection_subtree(
    session: Session, collection: Collection
) -> list[Collection]:
    """*collection* and its descendants, deepest first, so children go first."""
    rows = session.exec(
        select(Collection).where(
            (col(Collection.id) == collection.id)
            | col(Collection.path).startswith(collection.path + "/", autoescape=True)
        )
    ).all()
    return sorted(rows, key=lambda row: row.path.count("/"), reverse=True)


def restore_collection(session: Session, collection: Collection) -> list[int]:
    """Bring back *collection* and what its own deletion trashed with it.

    A recursive delete stamps every descendant it trashes with the root's
    ``deleted_at``; descendants trashed earlier stay in the Trash on their
    own. Restoring under a trashed parent would hide the collection again,
    and next to a live sibling of the same name would show two of one name.
    Both are refused before any row changes. Leaves the commit to the caller.
    """
    if collection.deleted_at is None:
        raise PurgeConflictError("collection_not_in_trash")
    if collection.parent_id is not None:
        parent = session.get(Collection, collection.parent_id)
        if parent is None or parent.deleted_at is not None:
            raise PurgeConflictError("collection_parent_in_trash")
    if _live_sibling_named(session, collection):
        raise PurgeConflictError("collection_already_exists")
    restored = [
        row
        for row in trashed_collection_subtree(session, collection)
        if row.deleted_at == collection.deleted_at
    ]
    for row in restored:
        restore_resource(session, row, commit=False)
    return sorted(int(row.id) for row in restored if row.id is not None)


def _live_sibling_named(session: Session, collection: Collection) -> bool:
    folded = collection.name.casefold()
    siblings = session.exec(
        select(Collection.name).where(
            Collection.parent_id == collection.parent_id,
            Collection.id != collection.id,
            live(Collection),
        )
    )
    return any(name.casefold() == folded for name in siblings)


@guarded_destructive_operation
def hard_delete_collection_tree(
    session: Session, collection: Collection, *, confirm_storage_risk: bool = False
) -> tuple[list[int], tuple[int, ...]]:
    """Purge a trashed Collection with its trashed descendants, deepest first.

    A live descendant is ``collection_has_children``. Each collection must
    pass ``collection_purge_blocker`` before any is removed, so a refusal
    leaves the whole tree in the Trash. Returns the purged ids and the storage
    intents to finish after the caller commits.
    """
    if collection.deleted_at is None:
        raise PurgeConflictError("collection_not_in_trash")
    tree = trashed_collection_subtree(session, collection)
    if any(row.deleted_at is None for row in tree):
        raise PurgeConflictError("collection_has_children")
    ids = [int(row.id) for row in tree if row.id is not None]
    for row in tree:
        assert row.id is not None
        blocker = collection_purge_blocker(session, row.id, purging=ids)
        if blocker is not None:
            raise PurgeConflictError(blocker)
    _require_storage_risk(
        operation="purge_collection",
        storage_backed=any(_collection_has_images(row) for row in tree),
        confirmed=confirm_storage_risk,
    )
    prepared = prepare_purge_deletions(
        session, tree, confirm_storage_risk=confirm_storage_risk
    )
    for row in tree:
        hard_delete_collection(
            session,
            row,
            confirm_storage_risk=confirm_storage_risk,
            prepared_deletions=prepared,
        )
    return ids, enqueue_purge_deletions(session, prepared)


def _collection_has_images(collection: Collection) -> bool:
    return bool(
        _COLLECTION_IMAGE_RE.search(collection.readme or "")
        or collection_covers.image_filename(collection)
    )


@guarded_destructive_operation
def hard_delete_collection(
    session: Session,
    collection: Collection,
    *,
    confirm_storage_risk: bool = False,
    prepared_deletions: PreparedPurge | None = None,
) -> None:
    """Permanently remove a Collection and its explicitly referenced images.

    Raises ``PurgeConflictError`` naming what still needs the Collection
    (``collection_purge_blocker``) before anything changes, never a foreign
    key failure.
    """
    if collection.id is None:
        return
    blocker = collection_purge_blocker(session, collection.id)
    if blocker is not None:
        raise PurgeConflictError(blocker)
    _require_storage_risk(
        operation="purge_collection",
        storage_backed=_collection_has_images(collection),
        confirmed=confirm_storage_risk,
    )
    own_deletions = prepared_deletions is None
    deletions = (
        prepare_purge_deletions(
            session, [collection], confirm_storage_risk=confirm_storage_risk
        )
        if own_deletions
        else prepared_deletions
    )
    assert deletions is not None
    _require_destructive_maintenance_safe(session)
    _claim_purge(session, collection)
    _release_collection_references(session, collection.id)
    session.delete(collection)
    content_changed(session, "collection", [collection.id])

    if own_deletions:
        enqueue_purge_deletions(session, deletions)


@guarded_destructive_operation
def hard_delete_model(
    session: Session,
    model: Model,
    *,
    ownership_preflighted: bool = False,
    confirm_storage_risk: bool = False,
    prepared_deletions: PreparedPurge | None = None,
) -> tuple[int, ...]:
    """Permanently remove a model, related DB rows, and stored blobs."""
    if model.id is None:
        return ()
    file_rows = session.exec(select(File).where(File.model_id == model.id)).all()
    documents = session.exec(
        select(Document).where(Document.model_id == model.id)
    ).all()
    has_cover = session.exec(
        select(ModelSourceCover.id)
        .join(ModelProvenanceSource)
        .where(ModelProvenanceSource.model_id == model.id)
        .limit(1)
    ).first()
    _require_storage_risk(
        operation="purge_model",
        storage_backed=bool(file_rows)
        or has_cover is not None
        or model.cover_filename is not None
        or any(_document_has_storage(doc) for doc in documents),
        confirmed=confirm_storage_risk,
    )

    own_deletions = prepared_deletions is None
    deletions = (
        prepare_purge_deletions(
            session, [model], confirm_storage_risk=confirm_storage_risk
        )
        if own_deletions
        else prepared_deletions
    )
    assert deletions is not None
    _require_destructive_maintenance_safe(session)

    _claim_purge(session, model)
    job_scope = deletions.job_scope
    if job_scope is None:
        job_scope = _stock_safe_job_scope(
            session,
            col(PrintJob.file_id).in_(
                select(col(File.id)).where(File.model_id == model.id)
            ),
        )
    else:
        # Use the same File set that was storage-preflighted and locked.
        file_rows = [file for file in deletions.files if file.model_id == model.id]
    model.thumbnail_file_id = None
    model.thumbnail_path = None
    session.add(model)
    session.flush()
    for file_row in file_rows:
        hard_delete_file(
            session,
            file_row,
            maintain_revision_invariant=False,
            ownership_preflighted=True,
            purge_claimed_by_parent=True,
            confirm_storage_risk=confirm_storage_risk,
            prepared_deletions=deletions,
            _checked_job_scope=job_scope,
        )
    for document in documents:
        hard_delete_document(
            session,
            document,
            confirm_storage_risk=confirm_storage_risk,
            prepared_deletions=deletions,
        )
    session.flush()

    session.exec(delete(ShareLink).where(col(ShareLink.model_id) == model.id))
    inbox_rows = session.exec(
        select(InboxItem).where(InboxItem.resulting_model_id == model.id)
    ).all()
    for inbox in inbox_rows:
        inbox.resulting_model_id = None
        session.add(inbox)
    session.exec(delete(ModelStar).where(col(ModelStar.model_id) == model.id))
    # Multipart compositions reference Models without owning them. Detach this
    # member before the restrictive Model FK is enforced; an empty part no
    # longer represents a useful choice and is removed, while its aggregate
    # remains available to be edited.
    member_part_ids = session.exec(
        select(MultipartModelChoice.multipart_part_id).where(
            col(MultipartModelChoice.model_id) == model.id
        )
    ).all()
    session.exec(
        delete(MultipartModelChoice).where(
            col(MultipartModelChoice.model_id) == model.id
        )
    )
    session.flush()
    for part_id in member_part_ids:
        if (
            session.exec(
                select(MultipartModelChoice.id)
                .where(MultipartModelChoice.multipart_part_id == part_id)
                .limit(1)
            ).first()
            is None
        ):
            session.exec(delete(MultipartPart).where(col(MultipartPart.id) == part_id))
    part_options.remove_model_from_groups(session, model.id)
    # Don't bulk-delete the tag links here: ``Model.tags`` is a link_model
    # (many-to-many) relationship, so deleting the model already removes its
    # ModelTagLink rows. Doing both makes the ORM's cascade try to delete rows
    # this manual DELETE already removed -> StaleDataError on commit (purging any
    # *tagged* model, including the expired-trash cron, would 500).
    session.delete(model)
    content_changed(session, "model", [model.id])

    if own_deletions:
        return enqueue_purge_deletions(session, deletions)
    return ()


def hard_delete_expired_models(
    session: Session,
    retention_days: int,
    *,
    confirm_storage_risk: bool = False,
) -> tuple[list[int], tuple[int, ...]]:
    if retention_days < 0:
        return [], ()

    cutoff = utcnow() - timedelta(days=retention_days)
    models = session.exec(
        select(Model).where(
            trashed(Model),
            col(Model.deleted_at) <= cutoff,
        )
    ).all()
    prepared = prepare_purge_deletions(
        session, models, confirm_storage_risk=confirm_storage_risk
    )
    purged_ids = [model.id for model in models if model.id is not None]
    for model in models:
        hard_delete_model(
            session,
            model,
            ownership_preflighted=True,
            confirm_storage_risk=confirm_storage_risk,
            prepared_deletions=prepared,
        )
    return purged_ids, enqueue_purge_deletions(session, prepared)


def _cleanup_orphan_blobs(session: Session) -> int:
    """Never infer ownership by walking configured storage.

    A local ``data_dir`` can be a mistakenly mounted user library, and absence
    from the database is not proof that PrintStash created a file.  Destructive
    cleanup is therefore limited to exact keys held by rows being hard-deleted
    above.  Failed writes clean up their own exact destinations at the write
    site.  Keep this compatibility seam (and the result field) as a no-op so
    older callers cannot accidentally reintroduce discovery-based deletion.
    """
    del session
    return 0


def gc_soft_deleted(
    retention_days: int | None = None,
    *,
    confirm_storage_risk: bool = False,
    scheduled: bool = True,
) -> dict[str, int]:
    """Hourly GC: purge expired trash rows and their exact owned blob keys.

    No-ops while a backup restore is in progress — restore replaces the DB
    file and disposes the engine, so a GC pass racing it would run queries
    against a database that no longer matches its connection.
    """
    from app.runtime.maintenance import restore_in_progress

    if restore_in_progress():
        logger.info("gc skipped: backup restore in progress")
        return {"rows": 0, "orphan_blobs": 0}
    effective_retention = (
        int(settings.trash_retention_days) if retention_days is None else retention_days
    )
    if effective_retention < 0:
        # Retention controls expiry, not the durable delete outbox.  A
        # previously authorized intent must still be retried while operators
        # keep trash indefinitely, otherwise disabling retention strands
        # already-purged bytes forever.
        logger.info("gc expiry skipped: trash retention is disabled")
        storage_result = process_storage_delete_intents()
        return {
            "rows": 0,
            "orphan_blobs": 0,
            "storage_completed": storage_result.completed,
            "storage_pending": storage_result.pending,
            "storage_blocked": storage_result.blocked,
        }
    cutoff = utcnow() - timedelta(days=effective_retention)
    purged = {"rows": 0, "orphan_blobs": 0}
    with get_session_factory().scoped_session() as session:
        expired_models = session.exec(
            select(Model).where(
                trashed(Model),
                col(Model.deleted_at) <= cutoff,
            )
        ).all()
        expired_documents = session.exec(
            select(Document).where(
                trashed(Document),
                col(Document.deleted_at) < cutoff,
            )
        ).all()
        expired_files = session.exec(
            select(File).where(
                trashed(File),
                col(File.deleted_at) < cutoff,
            )
        ).all()

        expired_model_ids = {
            int(model.id) for model in expired_models if model.id is not None
        }
        standalone_expired_files = [
            file_row
            for file_row in expired_files
            if file_row.model_id not in expired_model_ids
        ]

        resources_blocked = 0
        for model in expired_models:
            try:
                hard_delete_model(
                    session,
                    model,
                    confirm_storage_risk=confirm_storage_risk and not scheduled,
                )
                session.commit()
                purged["rows"] += 1
            except UnsafeStorageDeleteError:
                session.rollback()
                resources_blocked += 1
                logger.warning(
                    "gc skipped unverifiable model", extra={"model_id": model.id}
                )
        for document in expired_documents:
            if document.model_id in expired_model_ids:
                continue
            try:
                hard_delete_document(
                    session,
                    document,
                    confirm_storage_risk=confirm_storage_risk and not scheduled,
                )
                session.commit()
                purged["rows"] += 1
            except UnsafeStorageDeleteError:
                session.rollback()
                resources_blocked += 1
                logger.warning(
                    "gc skipped unverifiable document",
                    extra={"document_id": document.id},
                )
        for file_row in standalone_expired_files:
            try:
                hard_delete_file(
                    session,
                    file_row,
                    confirm_storage_risk=confirm_storage_risk and not scheduled,
                )
                session.commit()
                purged["rows"] += 1
            except UnsafeStorageDeleteError:
                session.rollback()
                resources_blocked += 1
                logger.warning(
                    "gc skipped unverifiable artifact", extra={"file_id": file_row.id}
                )
        expired_collections = session.exec(
            select(Collection).where(
                trashed(Collection),
                col(Collection.deleted_at) < cutoff,
            )
        ).all()
        # Children first: a parent purges only once nothing points at it.
        expired_collections = sorted(
            expired_collections, key=lambda row: row.path.count("/"), reverse=True
        )
        for collection in expired_collections:
            try:
                hard_delete_collection(
                    session,
                    collection,
                    confirm_storage_risk=confirm_storage_risk and not scheduled,
                )
                session.commit()
                purged["rows"] += 1
            except UnsafeStorageDeleteError as exc:
                session.rollback()
                resources_blocked += 1
                logger.warning(
                    "gc skipped blocked collection",
                    extra={"collection_id": collection.id, "reason": str(exc)},
                )
        for printer in session.exec(
            select(Printer)
            .where(trashed(Printer), col(Printer.deleted_at) < cutoff)
            .order_by(col(Printer.id))
        ).all():
            # Each independent printer needs its FK fence before this
            # transaction takes the browse lock. Committing here releases
            # the previous printer's browse lock before the next fence.
            try:
                hard_delete_printer(session, printer)
                session.commit()
            except PurgeConflictError:
                session.rollback()
                resources_blocked += 1
                logger.warning(
                    "gc skipped blocked printer",
                    extra={"printer_id": printer.id},
                )
            else:
                purged["rows"] += 1
        for model in (Tag, User):
            result = session.exec(
                delete(model).where(
                    trashed(model),
                    col(model.deleted_at) < cutoff,
                )
            )
            purged["rows"] += int(result.rowcount or 0)
        session.commit()
        storage_result = process_storage_delete_intents()
        purged["storage_completed"] = storage_result.completed
        purged["storage_pending"] = storage_result.pending
        purged["storage_blocked"] = storage_result.blocked
        orphan_result = sweep_orphaned_publications(session, get_backend())
        purged["publication_orphans_reclaimed"] = orphan_result.reclaimed
        purged["publication_orphans_cleared"] = orphan_result.cleared
        purged["publication_orphans_blocked"] = orphan_result.blocked
        purged["publication_orphans_pending"] = orphan_result.pending
        session.commit()
        purged["resources_blocked"] = resources_blocked
        purged["orphan_blobs"] = _cleanup_orphan_blobs(session)
    logger.info(
        "gc complete: rows=%s orphan_blobs=%s", purged["rows"], purged["orphan_blobs"]
    )
    return purged
