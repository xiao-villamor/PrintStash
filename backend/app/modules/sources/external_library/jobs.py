"""The Job that scans one Library source, and the source that says which."""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import ExternalLibrary, JobKind, LaneName, WorkPriority
from app.modules.work.contracts import JobContext, JobDefinition, Step, WorkItem

from .mounted_scan import scan_library
from .schedule import (
    libraries_due_for_scan,
    next_scheduled_scan,
    settle_failed_scan,
    take_request,
)


class ScanSource:
    """Libraries owed a scan: requested, scheduled, or stranded."""

    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        from app.modules.administration.runtime_config import external_libraries_enabled

        if not external_libraries_enabled(session):
            return []
        requested = {
            lib.id
            for lib in session.exec(
                select(ExternalLibrary).where(
                    col(ExternalLibrary.scan_requested_at).is_not(None)
                )
            ).all()
        }
        return [
            WorkItem(
                subject_key=f"library/{library_id}",
                priority=WorkPriority.INTERACTIVE
                if library_id in requested
                else WorkPriority.BACKFILL,
            )
            for library_id in libraries_due_for_scan(session, now=now)[:limit]
        ]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        return next_scheduled_scan(session, now=now)


def _library_id(subject: str) -> int:
    return int(subject.split("/", 1)[1])


def _scan_step(ctx: JobContext) -> None:
    library_id = _library_id(ctx.subject_key)
    _requested, relative_path = take_request(library_id)
    scan_library(library_id, relative_path=relative_path, job_context=ctx)


def _cancel_scan(session: Session, subject: str) -> None:
    library = session.get(ExternalLibrary, _library_id(subject))
    if library is not None:
        library.scan_requested_at = None
        library.scan_requested_path = None
        session.add(library)


def _failed_scan(session: Session, subject: str, reason: str) -> None:
    settle_failed_scan(session, _library_id(subject), reason)


def _retry_scan(session: Session, subject: str) -> bool:
    library = session.get(ExternalLibrary, _library_id(subject))
    if library is None:
        return False
    library.scan_requested_at = utcnow()
    session.add(library)
    return True


def definitions() -> list[JobDefinition]:
    return [
        JobDefinition(
            name=JobKind.SOURCES_SCAN,
            lane=LaneName.MAINTENANCE,
            steps=(Step(f"{JobKind.SOURCES_SCAN.value}.run", _scan_step),),
            source=ScanSource(),
            cancel=_cancel_scan,
            on_failure=_failed_scan,
            retry=_retry_scan,
            label="Library scans",
            adds_to_library=True,
        )
    ]
