"""How a Pending Import gives up its staged bytes, and how it leaves the inbox.

Owns the release of staged bytes, which a dismissal and a finished import both use,
and the removal of items: dismissal, the expiry of abandoned captures and the
pruning of old history.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    CaptureUploadSlot,
    InboxItem,
    InboxItemState,
    InboxSourceKind,
    StagingLease,
)
from app.db.session import get_session_factory
from app.modules.ingestion import staging_cleanup, staging_leases
from app.modules.ingestion.inbox import capture_slots
from app.modules.ingestion.inbox.lifecycle import PENDING_IMPORT
from app.modules.storage.storage_paths import unlink_managed_file


def prune_history(retention_days: int = 30) -> int:
    """Bound terminal capture history without recursively touching staging."""
    cutoff = utcnow() - timedelta(days=retention_days)
    with get_session_factory().scoped_session() as session:
        rows = session.exec(
            select(InboxItem).where(
                col(InboxItem.state).in_(
                    (InboxItemState.COMPLETED, InboxItemState.DISMISSED)
                ),
                InboxItem.updated_at < cutoff,
            )
        ).all()
        for row in rows:
            session.delete(row)
        session.commit()
        return len(rows)


def prune_expired_browser_leases() -> int:
    """Expire browser review items only after their exact lease is released.

    A sequential capture may be abandoned before its first reservation. It owns no
    bytes, so only the item expires and no source path is swept.

    Slot cleanup enqueues first: source rows and leases disappear only with a durable
    receipt-backed intent in the same transaction, and the delete processor runs after
    it commits. A browser-review expiry is terminal, while a job-owned lease means an
    interrupted import that stays retryable after exact cleanup. A lease whose unlink
    failed deliberately keeps its capacity charge, and its item stays in review.
    """
    from app.modules.storage.storage_deletion import process_storage_delete_intents

    with get_session_factory().scoped_session() as session:
        empty_captures = session.exec(
            select(InboxItem).where(
                InboxItem.source_kind == InboxSourceKind.BROWSER,
                InboxItem.state == InboxItemState.CAPTURED,
                col(InboxItem.capture_request_key).is_not(None),
                InboxItem.created_at
                <= utcnow() - timedelta(days=settings.staging_review_lease_days),
                ~select(CaptureUploadSlot.id)
                .where(CaptureUploadSlot.inbox_item_id == InboxItem.id)
                .exists(),
            )
        ).all()
        for row in empty_captures:
            PENDING_IMPORT.enter(row, InboxItemState.FAILED)
            row.error_code = "staging_expired"
            row.retryable = False
            row.updated_at = utcnow()
            session.add(row)
        expired = session.exec(
            select(StagingLease).where(StagingLease.expires_at <= utcnow())
        ).all()
        browser_lease_ids = {
            lease.id: lease.inbox_item_id
            for lease in expired
            if lease.inbox_item_id is not None
        }
        expired_slot_item_ids: dict[int, bool] = {}
        for lease in expired:
            slot_id = (
                lease.capture_upload_slot_id or lease.capture_upload_slot_origin_id
            )
            if slot_id is None:
                continue
            slot = session.get(CaptureUploadSlot, slot_id)
            if slot is None:
                continue
            expired_slot_item_ids[slot.inbox_item_id] = (
                expired_slot_item_ids.get(slot.inbox_item_id, False)
                or lease.job_id is not None
            )
        expired_items = len(empty_captures)
        for inbox_item_id, job_owned in expired_slot_item_ids.items():
            row = session.get(InboxItem, inbox_item_id)
            if row is None or row.state in {
                InboxItemState.COMPLETED,
                InboxItemState.DISMISSED,
            }:
                continue
            if not capture_slots.cleanup_capture_slots(session, row):
                continue
            PENDING_IMPORT.enter(row, InboxItemState.FAILED)
            row.error_code = "staging_expired"
            row.retryable = job_owned
            row.staging_key = None
            row.updated_at = utcnow()
            session.add(row)
            expired_items += 1
        staging_cleanup.prune_expired(session)
        for lease_id, inbox_item_id in browser_lease_ids.items():
            if session.get(StagingLease, lease_id) is not None:
                continue
            row = session.get(InboxItem, inbox_item_id)
            if row is None or row.state != InboxItemState.REVIEW:
                continue
            PENDING_IMPORT.enter(row, InboxItemState.FAILED)
            row.error_code = "staging_expired"
            row.retryable = False
            row.staging_key = None
            row.updated_at = utcnow()
            session.add(row)
            expired_items += 1
        session.commit()
    process_storage_delete_intents()
    return expired_items


def release_inbox_staging(session: Session, row: InboxItem) -> bool:
    lease = session.exec(
        select(StagingLease)
        .where(
            StagingLease.path == row.staging_key,
        )
        .limit(1)
    ).first()
    if lease is not None:
        owned = (row.job_id is not None and lease.job_id == row.job_id) or (
            row.id is not None and lease.inbox_item_id == row.id
        )
        if not owned:
            return False
        return staging_cleanup.release_lease(session, lease)
    if row.staging_key:
        unlink_managed_file(row.staging_key, settings.incoming_dir)
    return True


def dismiss(session: Session, row: InboxItem) -> None:
    if row.state in {InboxItemState.RESOLVING, InboxItemState.IMPORTING}:
        raise OperationError("pending_import_busy", kind=ErrorKind.CONFLICT)
    if row.source_kind == InboxSourceKind.BROWSER and row.id is not None:
        has_capture_slots = session.exec(
            select(CaptureUploadSlot.id).where(
                CaptureUploadSlot.inbox_item_id == row.id
            )
        ).first()
        if has_capture_slots is not None:
            released = capture_slots.cleanup_capture_slots(session, row)
        elif row.state == InboxItemState.COMPLETED:
            released = _dismiss_completed_browser_staging(session, row)
        else:
            released = _dismiss_browser_lease(session, row)
        if not released:
            raise OperationError("staging_cleanup_failed", kind=ErrorKind.CONFLICT)
        row.staging_key = None
        row.job_id = None
    elif row.staging_key:
        path = Path(row.staging_key)
        if not release_inbox_staging(session, row):
            raise OperationError("staging_cleanup_failed", kind=ErrorKind.CONFLICT)
        try:
            path.parent.rmdir()
        except OSError:
            pass
        row.staging_key = None
    PENDING_IMPORT.enter(row, InboxItemState.DISMISSED)
    row.updated_at = utcnow()
    session.add(row)
    session.commit()


def _dismiss_completed_browser_staging(session: Session, row: InboxItem) -> bool:
    """Dismiss terminal browser staging after import cleanup already ran.

    V2 capture completion removes its slot and lease rows before leaving the
    terminal inbox reference to the job for polling/history. In that case
    there is no lease left to return. Legacy browser uploads still retain a
    job-owned review lease and use the normal exact-identity cleanup path.
    """
    if row.job_id is None:
        return True
    has_job_lease = session.exec(
        select(StagingLease.id).where(StagingLease.job_id == row.job_id)
    ).first()
    if has_job_lease is None:
        return True
    return _dismiss_browser_lease(session, row)


def _dismiss_browser_lease(session: Session, row: InboxItem) -> bool:
    """Return a failed job lease to inbox ownership before exact dismissal.

    Expiry reconciliation can remove an already-missing staged file and its lease
    before the user dismisses the terminal review row. With no lease and no bytes left
    there is nothing owned to clean; a path that still exists fails closed.
    """
    assert row.id is not None
    try:
        if row.job_id is not None:
            staging_leases.return_inbox_lease_to_review(
                session, inbox_item_id=row.id, job_id=row.job_id
            )
        return staging_leases.dismiss_review_lease(session, inbox_item_id=row.id)
    except staging_leases.StagingLeaseNotFoundError as exc:
        if row.staging_key is None:
            return True
        try:
            Path(row.staging_key).lstat()
        except FileNotFoundError:
            return True
        except OSError:
            pass
        raise OperationError("staging_cleanup_failed", kind=ErrorKind.CONFLICT) from exc
    except staging_leases.StagingLeaseExpired as exc:
        raise OperationError("staging_expired", kind=ErrorKind.CONFLICT) from exc
    except staging_leases.StagingLeaseError as exc:
        raise OperationError("staging_cleanup_failed", kind=ErrorKind.CONFLICT) from exc
