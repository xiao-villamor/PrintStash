"""The bytes a browser capture transfers, one slot per object.

Owns a slot from its upload to its release: verifies and publishes the bytes
under their receipt, and gives them up only against that exact receipt.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.config import settings
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.core.metrics import record_capture_operation
from app.core.time import utcnow
from app.db.models import (
    CaptureUploadSlot,
    CaptureUploadSlotState,
    InboxItem,
    InboxItemState,
    IngestionScratchWindow,
    Job,
    StagingLease,
    StorageDeleteIntent,
)
from app.modules.ingestion import staging_leases
from app.modules.ingestion.inbox import stored_data
from app.modules.library import source_covers
from app.modules.media.source_cover_processing import process_source_cover_upload
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StorageBackend,
    StorageCollisionError,
    StorageTier,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import (
    enqueue_prevalidated_receipt,
    receipt_deletion_tier,
)
from app.modules.storage.storage_ownership import (
    abandon_publication,
    adopt_publication,
    prepare_file,
    provider_ref_for_backend,
)
from app.modules.storage.storage_publication import lock_publication_locator
from app.modules.work.jobs import TERMINAL_STATES
from app.modules.work.jobs import jobs as registry
from app.modules.work.staging_receipts import entry_present

logger = get_logger(__name__)


def _capture_provider_label(item: InboxItem | None) -> str:
    """The provider label for capture metrics, recorded after the upload commits."""
    if item is None:
        return "unknown"
    try:
        source = stored_data.stored_manifest(item.manifest_json).get("source")
    except OperationError:
        logger.error("pending import %s has an unreadable manifest", item.id)
        return "unknown"
    provider = source.get("provider") if isinstance(source, dict) else None
    return str(provider) if provider else "unknown"


def upload_capture_slot(
    session: Session,
    slot: CaptureUploadSlot,
    *,
    stream: BinaryIO,
    media_type: str | None,
    staged_path: Path | None = None,
) -> CaptureUploadSlot:
    """Validate the lease-owned spool before publishing its receipt.

    Direct service callers stream into the same deterministic, inode-bound
    spool used by the HTTP request handler.  There is deliberately no
    anonymous request/service temporary file for capture slots. The handler has
    already consumed its stream, so its exact lease-owned inode is hashed once here.

    A cover's dimensions and decoder safety are checked now. Its WebP normalization
    waits until the provenance source exists, after the artifact import.

    An earlier process may have published the exact object and died before it could
    commit the slot receipt. That durable intent is reconciled before a create-only
    retry. Only this slot's declared key and content can be adopted: a foreign or
    mismatched collision stays untouched and the pending lease stays retryable.

    Publication and the spool ownership transition are one caller transaction. The
    exact inode is removed before the commit; a failed commit rolls the rows back and
    abandons the backend receipt. Error paths release their own spool too, and a
    foreign replacement makes that a no-op by design.
    """
    item = session.get(InboxItem, slot.inbox_item_id)
    if item is None or item.state != InboxItemState.CAPTURED:
        raise ValueError("capture_upload_slot_not_uploadable")
    if media_type is None or media_type.split(";", 1)[0].lower() != slot.media_type:
        raise ValueError("capture_upload_media_type_mismatch")
    temporary: Path | None = staged_path
    try:
        if temporary is None:
            temporary = staging_leases.prepare_capture_slot_staging(
                session, slot_id=slot.id
            )
            temporary, size, actual_sha256 = staging_leases.stage_capture_slot_stream(
                session,
                slot_id=slot.id,
                stream=stream,
                max_bytes=settings.max_upload_bytes,
            )
        else:
            expected = staging_leases.capture_slot_staging_path(slot.id)
            if temporary != expected:
                raise ValueError("capture_upload_staging_path_invalid")
            lease = staging_leases._capture_slot_lease(session, slot.id)
            if staging_leases._matching_capture_staging_path(lease) is None:
                raise ValueError("capture_upload_staging_collision")
            digest = hashlib.sha256()
            size = 0
            with temporary.open("rb") as incoming:
                while chunk := incoming.read(1024 * 1024):
                    size += len(chunk)
                    digest.update(chunk)
            actual_sha256 = digest.hexdigest()
        if size != slot.size_bytes:
            raise ValueError("capture_upload_size_mismatch")
        if actual_sha256 != slot.sha256:
            raise ValueError("capture_upload_sha256_mismatch")
        if slot.role == "cover":
            if (
                slot.media_type
                not in {"image/jpeg", "image/png", "image/webp", "image/gif"}
                or size > 15 * 1024 * 1024
            ):
                raise ValueError("capture_cover_invalid")
            process_source_cover_upload(temporary.read_bytes(), slot.media_type)
        if slot.state == CaptureUploadSlotState.UPLOADED:
            return slot
        if slot.state != CaptureUploadSlotState.PENDING or not slot.storage_key:
            raise ValueError("capture_upload_slot_not_uploadable")
        backend = get_backend()
        if staging_leases.reconcile_capture_slot(session, backend, slot):
            session.commit()
            session.refresh(slot)
            return slot
        try:
            candidate = prepare_file(
                session,
                backend,
                slot.storage_key,
                temporary,
                object_kind="capture_upload_slot",
                sha256=slot.sha256,
            )
        except StorageCollisionError:
            if not staging_leases.reconcile_capture_slot(session, backend, slot):
                raise
            session.commit()
            session.refresh(slot)
            return slot
        receipt = candidate.receipt
        if receipt.size != slot.size_bytes:
            session.rollback()
            abandon_publication(session, candidate)
            raise ValueError("capture_upload_size_mismatch")
        try:
            slot.state = CaptureUploadSlotState.UPLOADED
            slot.receipt_json = _receipt_json(receipt)
            slot.uploaded_at = utcnow()
            slot.updated_at = utcnow()
            session.add(slot)
            staging_leases.record_capture_slot_receipt(
                session, slot_id=slot.id, receipt=receipt
            )
            if not staging_leases.remove_capture_slot_staging(session, slot_id=slot.id):
                raise ValueError("capture_upload_staging_cleanup_failed")
            session.flush()
            adopt_publication(session, candidate)
            session.commit()
            session.refresh(slot)
            item = session.get(InboxItem, slot.inbox_item_id)
            record_capture_operation(
                _capture_provider_label(item),
                "upload_slots",
                "success",
                0.0,
                uploaded_bytes=size,
            )
            return slot
        except Exception:
            session.rollback()
            abandon_publication(session, candidate)
            raise
    finally:
        if temporary is not None:
            try:
                if staging_leases.remove_capture_slot_staging(session, slot_id=slot.id):
                    session.commit()
            except Exception:  # noqa: BLE001 - cleanup must not mask the upload outcome
                session.rollback()
                logger.warning(
                    "capture slot staging cleanup failed slot_id=%s",
                    slot.id,
                    exc_info=True,
                )


def _receipt_json(receipt: CreationReceipt) -> str:
    """The binding captured at publication time.

    ``provider_ref`` never comes from the currently configured backend: a provider
    switch between upload and cleanup must fail closed, not relabel the object as
    belonging to its replacement.
    """
    return json.dumps(
        {
            "key": receipt.key,
            "size": receipt.size,
            "token": receipt.token,
            "backend": receipt.backend,
            "namespace": receipt.namespace,
            "etag": receipt.etag,
            "version_id": receipt.version_id,
            "device": receipt.device,
            "inode": receipt.inode,
            "ctime_ns": receipt.ctime_ns,
            "provider_ref": receipt.provider_ref,
        },
        sort_keys=True,
    )


def _receipt_from_json(value: str | None) -> CreationReceipt | None:
    try:
        return CreationReceipt(**json.loads(value or ""))
    except TypeError, ValueError:
        return None


@dataclass(frozen=True)
class _ProvenUpload:
    """A slot's published object, whose receipt still names this storage."""

    slot_id: str
    sha256: str
    receipt: CreationReceipt


def _receipt_order(receipt: CreationReceipt) -> tuple[str, str, str]:
    """The one order in which storage locators are locked."""
    return receipt.backend, receipt.namespace, receipt.key


def _slot_lease(slot: CaptureUploadSlot) -> SelectOfScalar[StagingLease]:
    return select(StagingLease).where(
        (StagingLease.capture_upload_slot_id == slot.id)
        | (StagingLease.capture_upload_slot_origin_id == slot.id)
    )


def _release_refusal(session: Session, row: InboxItem) -> str | None:
    """Lock Job then item, and say why the capture is not free to release.

    Claim and release share Job -> Inbox authority. An older execution's receipt
    remains a source custodian until its descriptor is closed.
    """
    if row.job_id is not None:
        job = registry.lock_execution(session, row.job_id)
        if job is None or job.state not in TERMINAL_STATES:
            return "capture import job is not terminal"
    current_binding = session.exec(
        select(InboxItem.job_id).where(InboxItem.id == row.id).with_for_update()
    ).first()
    if current_binding != row.job_id:
        return "capture import job changed"
    active_source = session.exec(
        select(IngestionScratchWindow.id)
        .join(Job, col(Job.id) == col(IngestionScratchWindow.origin_job_id))
        .where(Job.subject_key == f"inbox_item/{row.id}")
        .limit(1)
    ).first()
    if active_source is not None:
        return "capture import still reads its source"
    return None


def _prove_upload(
    session: Session,
    backend: StorageBackend,
    slot: CaptureUploadSlot,
    deletion_tier: StorageTier,
    *,
    durable_only: bool,
) -> _ProvenUpload | None:
    """Settle one slot's staging and prove its object, or None when it has none.

    Raises when either cannot be proven, which keeps the slot and its lease.

    ``durable_only`` is a terminal completion, which holds domain authority: partial
    spools and missing receipts stay with their durable staging owner, and recovery
    does their provider and filesystem work separately.

    A crash can leave bytes published while both receipt columns are still empty, so
    an unfinished slot is reconciled first. Without an object the durable intent is
    clean; an object that cannot be adopted keeps its ownership.

    A pending request can also die after writing its spool but before publication.
    That exact inode is released before the lease and slot rows go; replacements stay
    untouched. The lease may already belong to the import Job, where the origin column
    is the only slot identity left, so the exact row is passed on instead of being
    looked up through its pre-import owner.

    PrintStash 0.18.0 and earlier could prune an expired lease and leave its slot. Such
    a slot is settled when its spool is absent, so the capture can still be dismissed.
    """
    lease = session.exec(_slot_lease(slot)).first()
    if lease is None and (
        durable_only or entry_present(staging_leases.capture_slot_staging_path(slot.id))
    ):
        raise ValueError("capture upload slot lease missing")
    if (
        durable_only
        and lease is not None
        and (
            slot.state != CaptureUploadSlotState.UPLOADED
            or lease.device is not None
            or lease.inode is not None
        )
    ):
        raise ValueError("capture upload cleanup requires recovery")
    if slot.state != CaptureUploadSlotState.UPLOADED:
        recovered = staging_leases.reconcile_capture_slot(session, backend, slot)
        if (
            not recovered
            and slot.storage_key
            and backend.object_info(slot.storage_key) is not None
        ):
            raise ValueError("capture upload receipt missing")
    if (
        lease is not None
        and not durable_only
        and not staging_leases.remove_capture_slot_staging(session, lease=lease)
    ):
        raise ValueError("capture upload staging cleanup failed")
    receipt = _receipt_from_json(slot.receipt_json)
    if slot.state != CaptureUploadSlotState.UPLOADED:
        return None
    if receipt is None:
        raise ValueError("capture upload receipt missing")
    expected_namespace = backend.namespace_for(receipt.key)
    expected_ref = provider_ref_for_backend(backend, namespace=expected_namespace)
    if (
        receipt.backend != backend.backend_name
        or receipt.namespace != expected_namespace
        or receipt.provider_ref not in (None, expected_ref)
    ):
        raise ValueError("capture upload receipt provider mismatch")
    if (
        not durable_only
        and deletion_tier is StorageTier.VERIFIED
        and not backend.creation_matches(receipt)
    ):
        raise ValueError("capture upload receipt no longer matches")
    return _ProvenUpload(
        slot.id, slot.sha256, replace(receipt, provider_ref=expected_ref)
    )


def _lock_release(
    session: Session,
    row: InboxItem,
    slots: list[CaptureUploadSlot],
    uploads: list[_ProvenUpload],
    cover_candidates: tuple[source_covers.SourceCoverCandidate, ...],
) -> None:
    """Lock the slots, their leases, then every locator the release will touch."""
    session.exec(
        select(CaptureUploadSlot)
        .where(CaptureUploadSlot.inbox_item_id == row.id)
        .with_for_update()
    ).all()
    for slot in slots:
        session.exec(_slot_lease(slot).with_for_update()).all()
    if cover_candidates:
        receipts = [upload.receipt for upload in uploads]
        for candidate in cover_candidates:
            receipts.append(candidate.publication.receipt)
            if candidate.previous is not None:
                receipts.append(candidate.previous.receipt)
        for receipt in sorted(receipts, key=_receipt_order):
            lock_publication_locator(
                session,
                backend=receipt.backend,
                namespace=receipt.namespace,
                key=receipt.key,
            )


def _delete_slots(session: Session, slots: list[CaptureUploadSlot]) -> None:
    """Delete the leases, then their slots, leaving caller-held slots readable.

    Lease removals are flushed first; on SQLite the slot FK cascade otherwise races
    the ORM's pending lease DELETE. SQLAlchemy expires persistent instances on commit,
    so the deleted slots are expunged: reading the known id of one would otherwise
    raise ObjectDeletedError.
    """
    for slot in slots:
        lease = session.exec(_slot_lease(slot)).first()
        if lease is not None:
            session.delete(lease)
    session.flush()
    for slot in slots:
        session.delete(slot)
    session.flush()
    for slot in slots:
        session.expunge(slot)


def cleanup_capture_slots(
    session: Session,
    row: InboxItem,
    *,
    durable_only: bool = False,
    cover_candidates: tuple[source_covers.SourceCoverCandidate, ...] = (),
) -> bool:
    """Release exact slot receipts only after the whole inbox job is terminal.

    Every refusal is logged with its reason: the caller maps it to a bounded
    code such as ``staging_cleanup_failed``, which alone cannot say why. A refusal
    raised as ValueError names its reason; anything else is a fault and logs a trace.

    Where storage keeps file identity, the receipt proves each object now and again
    when the delete worker removes it. FUSE, virtiofs and network volumes cannot keep
    it, so a receipt never matches there. Their objects are proven by the SHA-256 the
    upload was verified against: the worker re-checks it inside its quarantine and
    retains changed bytes.

    No slot ownership is given up until every deletion intent is durable. Every probe
    and spool operation comes first, then the locks on all domain owners, then the
    storage anchors, so a failed later insert leaves the slot and lease rows intact.
    Intents this call created are compensated by hand rather than with a SQLite
    SAVEPOINT, whose release can commit an otherwise rollbackable implicit
    transaction.
    """
    if row.id is None:
        return False
    refusal = _release_refusal(session, row)
    if refusal is not None:
        logger.warning(
            "capture upload cleanup refused inbox_item_id=%s reason=%s",
            row.id,
            refusal,
        )
        return False
    slots = list(
        session.exec(
            select(CaptureUploadSlot).where(CaptureUploadSlot.inbox_item_id == row.id)
        )
    )
    backend = get_backend()
    deletion_tier = receipt_deletion_tier(backend)
    existing_intent_ids = {
        intent.id for intent in session.exec(select(StorageDeleteIntent)).all()
    }
    created_intents: list[StorageDeleteIntent] = []
    uploads: list[_ProvenUpload] = []
    try:
        for slot in slots:
            upload = _prove_upload(
                session, backend, slot, deletion_tier, durable_only=durable_only
            )
            if upload is not None:
                uploads.append(upload)
        session.flush()
        _lock_release(session, row, slots, uploads, cover_candidates)
        for upload in sorted(
            uploads, key=lambda upload: _receipt_order(upload.receipt)
        ):
            intent = enqueue_prevalidated_receipt(
                session,
                upload.receipt,
                object_kind="capture_upload_slot",
                sha256=upload.sha256,
                resource_kind="capture_upload_slot",
                resource_id=upload.slot_id,
                authorization=deletion_tier,
            )
            if intent.id not in existing_intent_ids:
                created_intents.append(intent)
        _delete_slots(session, slots)
    except Exception as exc:
        for intent in created_intents:
            session.delete(intent)
        session.flush()
        logger.warning(
            "capture upload cleanup refused inbox_item_id=%s reason=%s",
            row.id,
            exc,
            exc_info=not isinstance(exc, ValueError),
        )
        return False
    return True
