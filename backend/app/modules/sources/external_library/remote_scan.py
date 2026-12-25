"""Reconcile a remote source with the catalog, one bounded slice per call.

Remote sources are read-only and may take many Jobs to list. A slice resumes
the library's epoch, processes what fits, and either leaves a durable request
for the next slice or, at the end of the listing, applies what is absent.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import timedelta

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    ExternalLibrary,
    ExternalLibraryArchiveMode,
    ExternalLibraryScanStatus,
    ExternalLibraryTombstone,
    File,
    LibrarySourceKind,
)
from app.db.scopes import live
from app.db.session import SessionFactory, get_session_factory
from app.modules.storage.remote_deadline import remote_budget
from app.modules.work.contracts import JobContext, JobOutcome
from app.modules.work.jobs import failure_of

from .. import archived_models, source_archives
from ..library_source import LibrarySource, source_for_library
from ..library_source import timestamp as source_timestamp
from ..remote_discovery import report_progress, retire_inventory
from .folder_homes import remote_archive_home
from .progress import discovery_reporter
from .remote_epoch import RemoteEpoch
from .remote_items import (
    index_remote_archive,
    index_remote_file,
    refuse_oversized_archive,
    reindex_remote_file,
    remote_placement,
)
from .remote_slice import (
    DEADLINE_ERROR,
    PAGE_LIMIT,
    RemoteSlice,
    SliceDeadline,
    is_archive,
    take_slice,
)
from .retirement import report_archives
from .source_markers import SourceMarkers, is_current
from .summary import ScanSummary

logger = get_logger(__name__)

REMOTE_SCAN_LOCK = threading.Lock()
FAILURE_BACKOFF = timedelta(hours=24)


def scan_remote_library(
    library_id: int,
    *,
    job_context: JobContext | None = None,
    session_factory: SessionFactory | None = None,
) -> dict[str, object]:
    """Process one bounded remote page; absence is applied only at epoch end."""
    factory = session_factory or get_session_factory()
    if not REMOTE_SCAN_LOCK.acquire(blocking=False):
        return {"coalesced": True, "reason": "remote_scan_busy"}
    try:
        deadline = SliceDeadline()
        with remote_budget(deadline=deadline.at), factory.scoped_session() as session:
            return _scan_slice(session, library_id, deadline, job_context)
    finally:
        REMOTE_SCAN_LOCK.release()


def _scan_slice(
    session: Session,
    library_id: int,
    deadline: SliceDeadline,
    job_context: JobContext | None,
) -> dict[str, object]:
    """Run one slice, and settle the library however it ends."""
    library = session.get(ExternalLibrary, library_id)
    if library is None:
        raise ValueError(f"external library {library_id} not found")
    if library.source_kind == LibrarySourceKind.MOUNTED:
        raise ValueError("library_source_is_mounted")
    epoch = RemoteEpoch.current(session, library, library_id)
    summary = ScanSummary()
    backoff_until = epoch.checkpoint.backoff_until
    if backoff_until and ensure_utc(backoff_until) > utcnow():
        return {**summary.as_dict(), "backoff_until": backoff_until.isoformat()}
    source = source_for_library(library)
    library.last_scan_status = ExternalLibraryScanStatus.RUNNING
    session.add(library)
    session.commit()
    try:
        return _advance_epoch(epoch, library, source, deadline, summary, job_context)
    except asyncio.CancelledError as exc:
        _settle_cancelled(session, library_id, library, summary, exc)
        raise
    except Exception as exc:
        return _settle_failed(session, library_id, library, summary, exc, job_context)


def _advance_epoch(
    epoch: RemoteEpoch,
    library: ExternalLibrary,
    source: LibrarySource,
    deadline: SliceDeadline,
    summary: ScanSummary,
    job_context: JobContext | None,
) -> dict[str, object]:
    """List the next page, index what the slice takes, and store the result.

    Archives are recorded before any file: a restart resumes after the last
    committed file's cursor, which must not skip an archive before it.
    """
    session = epoch.session
    deadline.check()
    with report_progress(discovery_reporter(job_context)):
        page = source.list_page(
            library.source_prefix, cursor=epoch.checkpoint.cursor, limit=PAGE_LIMIT
        )
    indexing = library.archive_mode == ExternalLibraryArchiveMode.INDEX
    taken = take_slice(page, indexing=indexing)
    if library.archive_mode != ExternalLibraryArchiveMode.IGNORE:
        summary.archives = source_archives.record_archives(
            session,
            library,
            (
                source_archives.ArchiveSighting(
                    entry.key, entry.size, source_timestamp(entry.modified_at)
                )
                for entry in taken.archives
            ),
            scan=epoch.checkpoint.epoch,
            home=remote_archive_home(session, library),
            remark=True,
        )
    outcome = archived_models.ArchiveOutcome()
    _index_slice(
        epoch, library, source, taken, deadline, summary, outcome, indexing=indexing
    )
    checkpoint = epoch.checkpoint
    checkpoint.cursor = taken.page.next_cursor
    checkpoint.complete = taken.page.complete
    checkpoint.metadata_ops += taken.page.metadata_ops
    checkpoint.bytes_read += taken.bytes_to_read
    checkpoint.updated_at = utcnow()
    no_files_found = False
    if checkpoint.complete:
        session.flush()
        no_files_found = epoch.observed_nothing() and summary.skipped == 0
        epoch.conclude(library, summary, outcome, indexing=indexing)
    report_archives(session, epoch.library_id, summary, outcome, indexing=indexing)
    result = _store_result(epoch, library, summary, no_files_found=no_files_found)
    if checkpoint.complete and taken.page.inventory_id is not None:
        try:
            retire_inventory(taken.page.inventory_id)
        except SQLAlchemyError:
            logger.warning("remote discovery inventory cleanup deferred")
    if job_context is not None:
        job_context.finish(JobOutcome.COMPLETED, result=result)
    return result


def _index_slice(
    epoch: RemoteEpoch,
    library: ExternalLibrary,
    source: LibrarySource,
    taken: RemoteSlice,
    deadline: SliceDeadline,
    summary: ScanSummary,
    outcome: archived_models.ArchiveOutcome,
    *,
    indexing: bool,
) -> None:
    """Index every object the slice reads, committing after each one."""
    session, library_id = epoch.session, epoch.library_id
    keys = [entry.key for entry in taken.to_read]
    tombstones = set(
        session.exec(
            select(ExternalLibraryTombstone.source_key).where(
                ExternalLibraryTombstone.library_id == library_id,
                col(ExternalLibraryTombstone.cleared_at).is_(None),
                col(ExternalLibraryTombstone.source_key).in_(keys),
            )
        ).all()
    )
    indexed = {
        row.source_key: row
        for row in session.exec(
            select(File).where(
                File.external_library_id == library_id,
                live(File),
                col(File.source_key).in_(keys),
                ~archived_models.is_archived(),
            )
        ).all()
    }
    placement = remote_placement(session, library)
    if indexing:
        for entry in taken.oversized_archives:
            refuse_oversized_archive(session, library, entry, placement, outcome)
    now = utcnow()
    cursors = taken.cursors
    for entry in taken.to_read:
        deadline.check()
        row = indexed.get(entry.key)
        if indexing and is_archive(entry):
            index_remote_archive(
                epoch, library, source, entry, taken.listed_keys, placement, outcome
            )
        elif entry.key in tombstones:
            summary.skipped += 1
        elif row is None:
            row, moved = index_remote_file(
                session,
                library,
                source,
                entry,
                moved_from=epoch.move_origin(entry, taken.listed_keys),
            )
            if moved:
                summary.moved += 1
            else:
                summary.added += 1
        elif is_current(
            row,
            SourceMarkers(
                entry.size,
                source_timestamp(entry.modified_at),
                entry.etag,
                entry.version_id,
            ),
            now,
        ):
            summary.skipped += 1
        elif reindex_remote_file(session, row, source, entry):
            summary.updated += 1
        else:
            summary.skipped += 1
        epoch.observe(entry.key, row)
        if entry.key in cursors:
            epoch.resume_after(cursors[entry.key])


def _store_result(
    epoch: RemoteEpoch,
    library: ExternalLibrary,
    summary: ScanSummary,
    *,
    no_files_found: bool,
) -> dict[str, object]:
    """Commit the slice's outcome beside its checkpoint.

    A manual scan covers the whole epoch, not just this page, so an unfinished
    one keeps its request: a restart cannot strand a bounded slice between
    Jobs. ``no_files_found`` says that a finished scan observed no model file
    at all: the root is empty, missing (S3 keys are case-sensitive) or holds
    no supported format, which a quiet "+0" would hide.
    """
    checkpoint = epoch.checkpoint
    epoch.session.add(checkpoint)
    library.last_scanned_at = utcnow()
    library.last_scan_status = summary.status
    result = {
        **summary.as_dict(),
        "epoch": checkpoint.epoch,
        "complete": checkpoint.complete,
        "cursor": checkpoint.cursor,
        "metadata_ops": checkpoint.metadata_ops,
        "bytes_read": checkpoint.bytes_read,
        "no_files_found": no_files_found,
    }
    library.last_scan_summary = json.dumps(result)
    if not checkpoint.complete:
        library.scan_requested_at = library.scan_requested_at or utcnow()
    library.updated_at = utcnow()
    epoch.session.add(library)
    epoch.session.commit()
    return result


def _settle_cancelled(
    session: Session,
    library_id: int,
    library: ExternalLibrary,
    summary: ScanSummary,
    exc: BaseException,
) -> None:
    """Keep the epoch where a cancelled slice left it, without asking for more."""
    session.rollback()
    checkpoint = RemoteEpoch.current(session, library, library_id).checkpoint
    checkpoint.cursor = getattr(exc, "discovery_cursor", None) or checkpoint.cursor
    checkpoint.updated_at = utcnow()
    library.last_scan_status = ExternalLibraryScanStatus.PARTIAL
    summary.error = "remote_scan_cancelled"
    summary.aborted = True
    library.last_scan_summary = json.dumps(summary.as_dict())
    session.add(checkpoint)
    session.add(library)
    session.commit()


def _settle_failed(
    session: Session,
    library_id: int,
    library: ExternalLibrary,
    summary: ScanSummary,
    exc: Exception,
    job_context: JobContext | None,
) -> dict[str, object]:
    """Settle a slice that ran out of time, or whose source failed.

    Exhausting the slice is a successful handoff: it asks for the next one and
    completes its Job. Marking the Job failed would clear that request in the
    failure callback and overwrite PARTIAL with ERROR. Any other failure backs
    the library off.
    """
    session.rollback()
    out_of_time = str(exc) == DEADLINE_ERROR
    checkpoint = RemoteEpoch.current(session, library, library_id).checkpoint
    checkpoint.cursor = getattr(exc, "discovery_cursor", None) or checkpoint.cursor
    checkpoint.backoff_until = None if out_of_time else utcnow() + FAILURE_BACKOFF
    checkpoint.updated_at = utcnow()
    summary.error = failure_of(exc)
    summary.aborted = True
    library.last_scanned_at = utcnow()
    library.last_scan_status = ExternalLibraryScanStatus.ERROR
    if out_of_time:
        library.last_scan_status = ExternalLibraryScanStatus.PARTIAL
        library.scan_requested_at = library.scan_requested_at or utcnow()
    library.last_scan_summary = json.dumps(summary.as_dict())
    session.add(checkpoint)
    session.add(library)
    session.commit()
    if job_context is not None:
        if out_of_time:
            job_context.finish(JobOutcome.COMPLETED, result=summary.as_dict())
        else:
            job_context.finish(JobOutcome.FAILED, error=summary.error)
    return summary.as_dict()
