"""When a Library source is owed a scan, and who asked for it."""

from __future__ import annotations

import json
from datetime import datetime

from croniter import croniter
from sqlmodel import Session, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    ExternalLibrary,
    ExternalLibraryScanStatus,
    ExternalLibraryWatchMode,
    LibrarySourceKind,
)
from app.db.session import get_session_factory
from app.modules.storage.filesystem import FsKind


def should_watch(library: ExternalLibrary, fs_kind: FsKind) -> bool:
    """Whether real-time watching is active for *library* given its watch mode.

    ``auto`` watches local filesystems only.
    """
    if not library.enabled:
        return False
    if library.source_kind != LibrarySourceKind.MOUNTED:
        return False
    if library.watch_mode == ExternalLibraryWatchMode.OFF:
        return False
    if library.watch_mode == ExternalLibraryWatchMode.EVENTS:
        return True
    return fs_kind == "local"


def is_due(schedule: str, last_scanned_at: datetime | None, now: datetime) -> bool:
    """True if a cron *schedule* has fired since *last_scanned_at*.

    Empty/invalid schedules are manual-only and never due. A library that has
    never been scanned is due as soon as it has a valid schedule.
    """
    if not schedule or not croniter.is_valid(schedule):
        return False
    if last_scanned_at is None:
        return True
    base = ensure_utc(last_scanned_at)
    next_fire = croniter(schedule, base).get_next(datetime)
    return next_fire <= now


def settle_failed_scan(session: Session, library_id: int, reason: str) -> None:
    """Settle a scan whose Job gave up (its resubmits ran out, or it failed).

    Marks the library ERROR, releases its claim and stamps ``last_scanned_at``
    so the next attempt waits for the library's schedule. Without the stamp, a
    scan that crashes the process (a pathological file, issue #24) would be due
    again immediately and crash-loop; with it, at most one attempt per
    interval, and a manual scan is always still available.
    """
    library = session.get(ExternalLibrary, library_id)
    if library is None:
        return
    now = utcnow()
    library.last_scan_status = ExternalLibraryScanStatus.ERROR
    library.last_scan_summary = json.dumps({"error": reason})
    library.last_scanned_at = now
    library.scan_claim_token = None
    library.scan_claim_expires_at = None
    library.scan_job_id = None
    library.scan_requested_at = None
    library.scan_requested_path = None
    library.updated_at = now
    session.add(library)


def request_scan(
    session: Session, library_id: int, *, relative_path: str | None = None
) -> ExternalLibrary:
    """Record that a scan was asked for; the scan source turns it into a Job.

    Coalesces: a pending request for another folder (or for the whole
    library) widens this one to a full scan.
    """
    library = session.get(ExternalLibrary, library_id)
    if library is None:
        raise ValueError(f"external library {library_id} not found")
    if library.scan_requested_at is None:
        library.scan_requested_path = relative_path
    elif library.scan_requested_path != relative_path:
        library.scan_requested_path = None
    library.scan_requested_at = utcnow()
    session.add(library)
    session.commit()
    session.refresh(library)
    return library


def take_request(library_id: int) -> tuple[bool, str | None]:
    """Clear and return a pending request as this scan starts."""
    with get_session_factory().scoped_session() as session:
        library = session.get(ExternalLibrary, library_id)
        if library is None:
            return False, None
        requested = library.scan_requested_at is not None
        path = library.scan_requested_path
        library.scan_requested_at = None
        library.scan_requested_path = None
        session.add(library)
        session.commit()
        return requested, path


def libraries_due_for_scan(
    session: Session, *, now: datetime | None = None
) -> list[int]:
    """IDs of enabled libraries a scan is owed to right now.

    A library is owed a scan when someone requested one, when its cron
    schedule has fired since its last scan (manual-only libraries never are),
    or when a scan left it RUNNING and its claim has expired (the process
    running it died). A library whose scan is running under a live claim is
    skipped, so scans never overlap.
    """
    now = now or utcnow()
    due: list[int] = []
    for lib in session.exec(
        select(ExternalLibrary).where(ExternalLibrary.enabled)
    ).all():
        if lib.id is None:
            continue
        claim_live = (
            lib.scan_claim_token is not None
            and lib.scan_claim_expires_at is not None
            and ensure_utc(lib.scan_claim_expires_at) > now
        )
        if claim_live:
            continue
        if lib.scan_requested_at is not None:
            due.append(lib.id)
            continue
        if lib.last_scan_status == ExternalLibraryScanStatus.RUNNING:
            due.append(lib.id)
            continue
        if is_due(lib.scan_schedule, lib.last_scanned_at, now):
            due.append(lib.id)
    return due


def next_scheduled_scan(session: Session, *, now: datetime) -> datetime | None:
    """When the earliest library schedule fires next."""
    upcoming: list[datetime] = []
    for lib in session.exec(
        select(ExternalLibrary).where(ExternalLibrary.enabled)
    ).all():
        if not lib.scan_schedule or not croniter.is_valid(lib.scan_schedule):
            continue
        base = ensure_utc(lib.last_scanned_at) if lib.last_scanned_at else now
        upcoming.append(
            ensure_utc(croniter(lib.scan_schedule, base).get_next(datetime))
        )
    return min(upcoming) if upcoming else None
