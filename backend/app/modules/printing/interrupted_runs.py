"""Go on with the job of a print that its printer resumed after a power cut.

Creality's and Snapmaker's Klipper print the rest of the same file, restore the
time printed before the cut, and Moonraker gives it a new history job. So the
resumed run claims to have begun while the interrupted one was still open,
which no print started afresh can do.

Firmware and plugins that print a generated file, or that count from zero, leave
nothing that names the print they continue. Those stay separate jobs, because
joining two real prints would be worse than counting one twice.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import or_
from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import (
    FailureCategory,
    OperatorGateState,
    PrintFailure,
    PrintJob,
    PrintJobState,
)
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.db.scopes import live
from app.modules.printing import production_attempts
from app.modules.printing.attempt_shares import Counter
from app.modules.printing.printer_reports import CLOCK_TOLERANCE
from app.modules.printing.production_costing import forget_last_seen
from app.modules.printing.run_matching import RunReport

_WATCHED_SOURCES = ("external", "vault")


def _last_job(session: Session, printer_id: int) -> PrintJob | None:
    """The printer's newest job, unless one is still open."""
    jobs = select(PrintJob).where(PrintJob.printer_id == printer_id, live(PrintJob))
    if session.exec(jobs.where(ACTIVE_PRINT_STATE_PREDICATE).limit(1)).first():
        return None
    return session.exec(
        jobs.where(
            or_(
                col(PrintJob.started_at).is_not(None),
                col(PrintJob.finished_at).is_not(None),
            ),
            PrintJob.state != PrintJobState.QUEUED,
        )
        .order_by(col(PrintJob.created_at).desc(), col(PrintJob.id).desc())
        .limit(1)
        .with_for_update()
    ).first()


def _lost_its_printer(session: Session, job: PrintJob) -> bool:
    if job.state is not PrintJobState.FAILED:
        return False
    if job.error == PROVIDER_JOB_DISAPPEARED:
        return True
    failure = session.get(PrintFailure, job.id)
    return failure is not None and failure.category is FailureCategory.POWER_LOSS


def _continues(job: PrintJob, report: RunReport) -> bool:
    """Whether the run claims to have begun before PrintStash saw the job stop.

    An end later than the last change to the job was dated by a printer whose
    clock runs ahead, and any new print would seem to begin before it.
    """
    if (
        report.total_duration is None
        or job.finished_at is None
        or ensure_utc(job.finished_at) > ensure_utc(job.updated_at)
        or job.remote_filename != report.filename
        or report.run.names(job)
    ):
        return False
    began = ensure_utc(report.observed_at) - timedelta(seconds=report.total_duration)
    return began < ensure_utc(job.finished_at) - CLOCK_TOLERANCE


def resume(session: Session, report: RunReport) -> PrintJob | None:
    """Reopen the job this run continues, with the run as its next attempt.

    A job with a verified spool has already drawn its filament, so it stays
    closed.
    """
    if not report.moonraker or not report.active:
        return None
    job = _last_job(session, report.printer_id)
    if (
        job is None
        or job.source not in _WATCHED_SOURCES
        or job.spool_selection_target is not None
        or not _continues(job, report)
        or not _lost_its_printer(session, job)
    ):
        return None
    production_attempts.retire_for_resumption(
        session,
        job,
        {
            Counter.DURATION: report.total_duration,
            Counter.FILAMENT: report.filament_used_mm,
        },
    )
    forget_last_seen(job)
    job.error = None
    job.retryable = False
    job.operator_gate_state = OperatorGateState.NOT_REQUIRED
    session.flush()
    return job
