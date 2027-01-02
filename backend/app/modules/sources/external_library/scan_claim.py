"""The claim one mounted scan holds on its library, from start to settlement.

A library is scanned by one pass at a time. Every way a claimed scan ends goes
through its claim, so the library always lands in a terminal state: the
schedule skips a library that is RUNNING under a live claim, and one stranded
there would miss every scan until the claim expired.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import update
from sqlmodel import Session, col, or_

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import ExternalLibrary, ExternalLibraryScanStatus
from app.db.session import SessionFactory
from app.modules.work.contracts import JobContext, JobOutcome
from app.modules.work.jobs import failure_of

from ..root_binding import ExternalRootBindingError, assert_source_root
from .summary import ScanSummary

logger = get_logger(__name__)

CLAIM_LIFETIME = timedelta(hours=1)


@dataclass(frozen=True)
class RemovalJudgement:
    """A full scan's absence verdict, stored on the library when it finishes.

    ``pending`` is the number of removals awaiting approval (``None`` when
    the scan applied them). Judging consumes any approval either way.
    """

    pending: int | None


@dataclass(frozen=True)
class ScanClaim:
    """The right to write one library's scan result, while *token* is current."""

    session: Session
    session_factory: SessionFactory
    library_id: int
    library: ExternalLibrary
    token: str
    job_context: JobContext | None

    def finish(
        self, summary: ScanSummary, *, judgement: RemovalJudgement | None = None
    ) -> None:
        """Store the scan's outcome and release the claim.

        A scan that outlived its claim writes nothing: another scan holds the
        library now, and its result is the newer one.
        """
        library = self.library
        self.session.refresh(library)
        if library.scan_claim_token != self.token:
            logger.warning(
                "scan[lib=%s] lost claim before terminal update; preserving newer claim",
                self.library_id,
            )
            return
        if judgement is not None:
            library.pending_removal_count = judgement.pending
            library.approved_removal_count = None
        library.last_scanned_at = utcnow()
        library.last_scan_status = summary.status
        library.last_scan_summary = json.dumps(summary.as_dict())
        library.scan_claim_token = None
        library.scan_claim_expires_at = None
        library.scan_job_id = None
        library.updated_at = utcnow()
        self.session.add(library)
        self.session.commit()

    def abort(
        self,
        summary: ScanSummary,
        error: str | None,
        *,
        judgement: RemovalJudgement | None = None,
    ) -> dict[str, object]:
        """Finish as an error that changed nothing further.

        A scan the absence guard blocked did its job: it found the source and
        proposes removals for approval. Its Job completes with that proposal
        as its result (a failed Job would replace the library's summary with
        the bare error); the library still shows the error until it is
        resolved.
        """
        if error is not None:
            summary.error = error
        summary.aborted = True
        self.session.rollback()
        self.finish(summary, judgement=judgement)
        if self.job_context is not None:
            if summary.pending_removals is not None:
                self.job_context.finish(JobOutcome.COMPLETED, result=summary.as_dict())
            else:
                self.job_context.finish(JobOutcome.FAILED, error=summary.error)
        return summary.as_dict()


def source_root_error(library: ExternalLibrary, exc: ExternalRootBindingError) -> str:
    """The scan error recorded for a mounted root that cannot be scanned."""
    if not library.writeback_enabled and exc.state in {"missing", "unreadable"}:
        return "root_path_missing_or_unreadable"
    return failure_of(exc)


def refuse_unusable_root(
    session: Session, library: ExternalLibrary, job_context: JobContext | None
) -> dict[str, object] | None:
    """The recorded failure of a scan whose root cannot be used, if it cannot.

    A request can arrive while a root is unmounted or replaced. Refusing
    before any claim means callers never queue work against an unusable
    namespace.
    """
    try:
        assert_source_root(library)
    except ExternalRootBindingError as exc:
        summary = ScanSummary(error=source_root_error(library, exc), aborted=True)
        library.last_scanned_at = utcnow()
        library.last_scan_status = summary.status
        library.last_scan_summary = json.dumps(summary.as_dict())
        library.updated_at = utcnow()
        session.add(library)
        session.commit()
        if job_context is not None:
            job_context.finish(JobOutcome.FAILED, error=summary.error)
        return summary.as_dict()
    return None


def claim_scan(
    session: Session,
    library_id: int,
    job_context: JobContext | None,
    *,
    session_factory: SessionFactory,
) -> ScanClaim | None:
    """Take a library's scan and mark it RUNNING; ``None`` if another holds it.

    The claim is one conditional write, so of two scans that start together
    exactly one takes it. An expired claim belongs to a scan that died.
    """
    token = uuid.uuid4().hex
    now = utcnow()
    claimed = session.exec(
        update(ExternalLibrary)
        .execution_options(synchronize_session=False)
        .where(
            col(ExternalLibrary.id) == library_id,
            or_(
                col(ExternalLibrary.scan_claim_token).is_(None),
                col(ExternalLibrary.scan_claim_expires_at) <= now,
            ),
        )
        .values(
            scan_claim_token=token,
            scan_claim_expires_at=now + CLAIM_LIFETIME,
            scan_job_id=job_context.job_id if job_context is not None else None,
        )
        .returning(col(ExternalLibrary.id))
    ).scalar_one_or_none()
    session.commit()
    if claimed is None:
        return None
    library = session.get(ExternalLibrary, library_id)
    if library is None:
        raise ValueError(f"external library {library_id} not found")
    library.last_scan_status = ExternalLibraryScanStatus.RUNNING
    session.add(library)
    session.commit()
    return ScanClaim(session, session_factory, library_id, library, token, job_context)


def coalesce(
    session: Session, library_id: int, job_context: JobContext | None
) -> dict[str, object]:
    """Answer a scan that found another one running with that scan's Job."""
    current = session.get(ExternalLibrary, library_id)
    result = {
        "coalesced": True,
        "job_id": current.scan_job_id if current is not None else None,
    }
    if job_context is not None:
        job_context.finish(JobOutcome.COMPLETED, result=result)
    return result
