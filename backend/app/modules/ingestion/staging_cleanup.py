"""Staging cleanup."""

from __future__ import annotations

import stat
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from sqlalchemy import exists, or_
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    ACTIVE_JOB_STATES,
    CaptureUploadSlot,
    File,
    IngestRequest,
    IngestRequestKind,
    Job,
    JobState,
    StagingLease,
    User,
)
from app.db.transactions import begin_write
from app.modules.storage.storage_backend.contracts import (
    StorageBackend,
)
from app.modules.work.staging_receipts import (
    entry_present,
    quarantine_entry_path,
    releasable,
)

from .staging_leases import active_slice_sources, quarantine_owned_file

if TYPE_CHECKING:
    from app.modules.storage.storage_inventory import StorageInventory


def release_lease(session: Session, lease: StagingLease) -> bool:
    """Release an exact receipt, preserving replacements and uncertain ownership."""
    if lease.capture_upload_slot_origin_id is not None:
        return False
    path = Path(lease.path)
    if lease.device is not None and lease.inode is not None:
        if quarantine_owned_file(
            path,
            receipt_id=lease.id,
            device=lease.device,
            inode=lease.inode,
            ctime_ns=lease.ctime_ns,
            size_bytes=lease.size_bytes,
        ):
            session.delete(lease)
            return True
    if not entry_present(path) and not entry_present(
        quarantine_entry_path(path, lease.id)
    ):
        session.delete(lease)
        return True
    return False


def release_job(session: Session, job_id: str) -> int:
    leases = session.exec(
        select(StagingLease).where(StagingLease.job_id == job_id)
    ).all()
    released = sum(release_lease(session, lease) for lease in leases)
    session.flush()
    return released


def reconcile_jobs(session: Session, *, job_id: str | None = None) -> int:
    """Reclaim committed imports; retain active/review/failed inputs until expiry."""
    import json

    statement = (
        select(Job, IngestRequest)
        .join(IngestRequest, col(IngestRequest.job_id) == col(Job.id))
        .where(
            col(Job.state).in_(
                (JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED)
            )
        )
    )
    statement = statement.where(
        col(Job.id).in_(
            select(StagingLease.job_id).where(
                col(StagingLease.capture_upload_slot_origin_id).is_(None)
            )
        )
    )
    if job_id is not None:
        statement = statement.where(Job.id == job_id)
    released = 0
    for job, request in session.exec(statement).all():
        if job.state == JobState.CANCELLED:
            released += release_job(session, job.id)
            continue
        if request.kind == IngestRequestKind.UPLOAD:
            if job.state == JobState.COMPLETED:
                payload = json.loads(job.status_json)
                if (
                    payload.get("completion") == "complete"
                    and payload.get("deduplicated") == 1
                    and payload.get("file_id") is not None
                ):
                    released += release_job(session, job.id)
                    continue
            selection = json.loads(request.selection_json)
            key = selection.get("ingestion_key")
            if key is None:
                key = job.id
            committed = session.exec(
                select(File.id).where(File.ingestion_key == key)
            ).first()
            if committed is not None:
                released += release_job(session, job.id)
        elif request.kind == IngestRequestKind.ARCHIVE_SELECTION:
            payload = json.loads(job.status_json)
            if (
                job.state == JobState.COMPLETED
                and payload.get("completion") == "complete"
            ):
                released += release_job(session, job.id)
        # Archive inspection produces a review manifest, not committed imports.
    return released


def discard(job_id: str, *, actor: User) -> None:
    """Serialize discard and retry on the Job row, without exposing a pathname."""
    import json

    from app.core.errors import ErrorKind, OperationError
    from app.db.session import get_session_factory
    from app.modules.work.jobs import status_of
    from app.modules.work.service import visible_to

    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        row = session.exec(
            select(Job).where(Job.id == job_id).with_for_update()
        ).first()
        if row is None or not visible_to(status_of(row), actor):
            raise OperationError("job_not_found", kind=ErrorKind.NOT_FOUND)
        request = session.get(IngestRequest, job_id)
        if request is None or not status_of(row).terminal:
            raise OperationError("staging_job_not_terminal", kind=ErrorKind.CONFLICT)
        leases = list(
            session.exec(select(StagingLease).where(StagingLease.job_id == job_id))
        )
        if not all(releasable(lease) for lease in leases):
            raise OperationError("staging_ownership_uncertain", kind=ErrorKind.CONFLICT)
        uncertain = False
        for lease in leases:
            if not release_lease(session, lease):
                uncertain = True
        payload = json.loads(row.status_json)
        payload["retryable"] = False
        row.status_json = json.dumps(payload, separators=(",", ":"))
        session.add(row)
        # Cleanup is a filesystem mutation: retain progress if a later receipt
        # loses its proof. The remaining uncertain lease stays charged.
        session.commit()
        if uncertain:
            raise OperationError("staging_ownership_uncertain", kind=ErrorKind.CONFLICT)


def prune_expired(
    session: Session,
    *,
    now: datetime | None = None,
    backend: StorageBackend | None = None,
) -> tuple[int, int]:
    """Remove expired rows; unlink only exact files. Returns (rows, files).

    A lease whose capture slot still exists is the only proof that lets the inbox
    expire the capture and delete what it uploaded, so it is left to that owner.
    """
    timestamp = now or utcnow()
    rows = list(
        session.exec(
            select(StagingLease).where(
                StagingLease.expires_at <= timestamp,
                ~exists().where(
                    or_(
                        col(CaptureUploadSlot.id)
                        == col(StagingLease.capture_upload_slot_id),
                        col(CaptureUploadSlot.id)
                        == col(StagingLease.capture_upload_slot_origin_id),
                    )
                ),
                or_(
                    col(StagingLease.job_id).is_(None),
                    col(StagingLease.job_id).not_in(
                        select(Job.id).where(col(Job.state).in_(ACTIVE_JOB_STATES))
                    ),
                ),
            )
        )
    )
    if any(lease.slice_filename is not None for lease in rows):
        begin_write(session, immediate=True)
        expired_sources = set(
            session.exec(
                select(StagingLease.id)
                .where(
                    col(StagingLease.slice_filename).is_not(None),
                    StagingLease.expires_at <= timestamp,
                )
                .with_for_update(skip_locked=True)
            )
        )
        expired_sources.difference_update(active_slice_sources(session))
        rows = [
            lease
            for lease in rows
            if lease.slice_filename is None or lease.id in expired_sources
        ]
    removed = unlinked = 0
    cover_leases: list[StagingLease] = []
    for lease in rows:
        if lease.model_source_cover_id is not None:
            # Prepare all filesystem work before cover recovery takes storage
            # anchors; its owner probes the entire cover batch before SQL.
            cover_leases.append(lease)
            continue
        path = Path(lease.path)
        quarantine = quarantine_entry_path(path, lease.id)
        if lease.device is not None and lease.inode is not None:
            if quarantine_owned_file(
                path,
                receipt_id=lease.id,
                device=lease.device,
                inode=lease.inode,
                ctime_ns=lease.ctime_ns,
                size_bytes=lease.size_bytes,
            ):
                unlinked += 1
                session.delete(lease)
                removed += 1
                continue
            if entry_present(quarantine) or entry_present(path):
                continue
        try:
            path.lstat()
        except FileNotFoundError:
            session.delete(lease)
            removed += 1
            continue
        except OSError:
            pass
        # Keep uncertain rows charged. A replaced or inaccessible pathname is
        # not evidence that this lease's bytes were safely reclaimed.
        continue
    if cover_leases:
        from app.modules.library import source_covers
        from app.modules.storage.storage_backend.runtime import get_backend

        removed += source_covers.expire_pending_many(
            session, backend or get_backend(), leases=cover_leases
        )
    session.flush()
    return removed, unlinked


class StagingCleanupResult(TypedDict):
    leases_removed: int
    files_removed: int
    inventory: StorageInventory


def cleanup_expired_staging(session: Session, actor: User) -> StagingCleanupResult:
    """Explicit cleanup delegates receipt validation to the existing owner."""
    from app.modules.administration import audit
    from app.modules.storage.capacity_observability import record_cleanup
    from app.modules.storage.storage_backend.runtime import get_backend
    from app.modules.storage.storage_inventory import inventory, record_sample

    try:
        removed, unlinked = prune_expired(session, backend=get_backend())
    except Exception:
        record_cleanup("staging", "error")
        raise
    session.commit()
    audit.record(
        session,
        action="storage.cleanup_expired_staging",
        resource_type="storage",
        actor_id=actor.id,
        diff={"leases_removed": removed, "files_removed": unlinked},
    )
    current = inventory(session)
    record_sample(session, current)
    record_cleanup("staging", "success")
    return {"leases_removed": removed, "files_removed": unlinked, "inventory": current}


# An upload streams into ``_incoming`` before its lease commits, so a process
# that dies in between leaves bytes no receipt names and no capacity sum sees.
# Nothing at the top of ``_incoming`` legitimately outlives this without a
# lease: an upload becomes leased or is unlinked by its own request, and an
# import's extracted entries live only as long as its Job.
UNRECEIPTED_INCOMING_AGE = timedelta(hours=24)


def sweep_unreceipted_incoming(
    session: Session, *, incoming: Path, now: datetime
) -> int:
    """Unlink old top-level files in *incoming* that no staging lease names.

    Only the process holding the vault's API lock calls this, at startup,
    before it accepts uploads. Subdirectories belong to owners that recover
    them by their own receipts (scratch windows, capture slots, the Inbox,
    chunked uploads) and are left alone, as are links and anything younger
    than :data:`UNRECEIPTED_INCOMING_AGE`. Returns the number of files removed.
    """
    try:
        entries = list(incoming.iterdir())
    except FileNotFoundError:
        return 0
    leased = set(
        session.exec(
            select(StagingLease.path).where(
                col(StagingLease.path).startswith(f"{incoming}/")
            )
        )
    )
    cutoff = (now - UNRECEIPTED_INCOMING_AGE).timestamp()
    removed = 0
    for entry in entries:
        if str(entry) in leased:
            continue
        try:
            status = entry.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(status.st_mode) or status.st_mtime > cutoff:
            continue
        entry.unlink(missing_ok=True)
        removed += 1
    return removed
