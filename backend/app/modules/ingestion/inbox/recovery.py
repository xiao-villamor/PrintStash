"""Pending Imports a stopped process left halfway.

Owns the startup passes that settle interrupted items, finish pending capture
cleanups and reconcile storage publications.
"""

from __future__ import annotations

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import InboxItem, InboxItemState
from app.db.session import get_session_factory
from app.modules.ingestion import staging_leases
from app.modules.ingestion.inbox import capture_slots, completion
from app.modules.library import source_covers
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.modules.storage.storage_backend.runtime import (
    StorageBackendNotBound,
    get_backend,
)
from app.modules.work.contracts import JobExecution
from app.modules.work.jobs import jobs as registry

logger = get_logger(__name__)


def reconcile_interrupted_items() -> int:
    completed_imports: list[tuple[int, JobExecution]] = []
    with get_session_factory().scoped_session() as session:
        # Capture slot publication is independent of inbox state. Recover all
        # durable slot intents before interrupted imports are retried/dismissed.
        # Startup historically invokes this function before composing the
        # storage adapter. Defer only the storage portion in that narrow
        # window; upload retry/dismiss and the post-bind recovery pass still
        # use the same exact backend reconciliation seam.
        try:
            backend = get_backend()
        except StorageBackendNotBound:
            backend = None
        if backend is not None:
            _reconcile_storage_publications(session, backend)
        rows = session.exec(
            select(InboxItem).where(
                col(InboxItem.state).in_(
                    (InboxItemState.RESOLVING, InboxItemState.IMPORTING)
                )
            )
        ).all()
        settled = 0
        for row in rows:
            job = registry.get(row.job_id) if row.job_id else None
            if row.state == InboxItemState.RESOLVING and job is None:
                # A resolve has no Job row of its own to resume; hand it back to
                # the resolve source, which finds CAPTURED items by itself.
                row.state = InboxItemState.CAPTURED
            elif job is not None and not job.terminal:
                # The reconciler resumes an interrupted Job; nothing to settle.
                continue
            elif (
                row.state == InboxItemState.IMPORTING
                and job is not None
                and job.state == "completed"
                and job.model_id is not None
            ):
                if row.id is not None and row.job_id is not None:
                    job_row = registry.row(session, row.job_id)
                    assert job_row is not None
                    completed_imports.append(
                        (
                            row.id,
                            JobExecution(
                                job_row.id, job_row.attempts, job_row.execution_epoch
                            ),
                        )
                    )
                continue
            else:
                row.state = InboxItemState.FAILED
                row.error_code = "import_interrupted"
                row.retryable = True
            row.updated_at = utcnow()
            session.add(row)
            settled += 1
        session.commit()
    for item_id, execution in completed_imports:
        # Preserve every durable terminalization step: per-file results,
        # optional source cover, capture receipt cleanup, and rollback rules.
        completion.finish_import(item_id, execution, get_session_factory())
    _recover_completed_capture_cleanups()
    return settled + len(completed_imports)


def _recover_completed_capture_cleanups() -> int:
    """Finish only the durable cleanup for completed browser captures.

    A process can commit the imported Model and result rows before the final
    capture-slot cleanup transaction succeeds.  Those items must not be sent
    through ingestion again: the imported result is already authoritative.
    Each item gets its own transaction so an unproven cleanup rolls back all
    lease/intent mutations and leaves the warning visible for a later retry.
    """
    with get_session_factory().scoped_session() as session:
        item_ids = session.exec(
            select(InboxItem.id).where(
                InboxItem.state == InboxItemState.COMPLETED,
                col(InboxItem.retryable).is_(True),
                InboxItem.error_code == "capture_upload_cleanup_pending",
            )
        ).all()

    recovered = 0
    for item_id in item_ids:
        if item_id is None:
            continue
        with get_session_factory().scoped_session() as session:
            row = session.get(InboxItem, item_id)
            if (
                row is None
                or row.state != InboxItemState.COMPLETED
                or not row.retryable
                or row.error_code != "capture_upload_cleanup_pending"
            ):
                continue
            if not capture_slots.cleanup_capture_slots(session, row):
                session.rollback()
                continue
            row.error_code = None
            row.retryable = False
            row.updated_at = utcnow()
            session.add(row)
            try:
                session.commit()
            except SQLAlchemyError:
                # The item stays retryable; the next recovery pass tries again.
                session.rollback()
                logger.warning(
                    "capture upload cleanup recovery could not commit item_id=%s",
                    item_id,
                    exc_info=True,
                )
                continue
            recovered += 1
    return recovered


def _reconcile_storage_publications(session: Session, backend: StorageBackend) -> int:
    """Reconcile storage intents in one caller-owned DB transaction."""
    recovered = staging_leases.reconcile_capture_slots(session, backend)
    # Publication recovery handles objects that reached the backend before a
    # process died. Any remaining lease-owned deterministic spool is a request
    # partial and can be removed by inode proof; unknown directory contents are
    # never discovered or deleted.
    staging_leases.reconcile_capture_staging(session)
    recovered += source_covers.reconcile_pending(session, backend)
    session.commit()
    return recovered


def reconcile_storage_publications() -> int:
    """Run receipt recovery after the storage backend has been composed.

    Application startup historically invokes inbox recovery before binding the
    backend. The composition root can call this explicit pass immediately
    after binding, while request retry/dismiss paths remain self-healing.
    """
    backend = get_backend()
    with get_session_factory().scoped_session() as session:
        return _reconcile_storage_publications(session, backend)
