"""Which active prints are watched, when each is looked at next, and what was seen."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, or_, update
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc
from app.db.models import (
    FailureDetector,
    JobKind,
    NotificationEventType,
    Printer,
    PrinterFailureSettings,
    PrintFailureAlert,
    PrintFailureWatch,
    PrintJob,
    PrintJobState,
)
from app.db.models.failure_alerts import (
    FAILURE_DETECTOR_ID,
    DetectorProblem,
    FailureAlertState,
    WatchProblem,
)
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.scopes import live
from app.modules.notifications.notifications import enqueue_for_event
from app.modules.printing.failure_alerts.detector import Detector
from app.modules.printing.failure_alerts.smoothing import WARM_UP_S, Evidence
from app.modules.work.contracts import WorkItem
from app.modules.work.submission import nudge_after_commit

logger = get_logger(__name__)

SUBJECT = "failure-watch"
SAMPLE_S = 15
BUSY_CAMERA_S = 5
MAX_BACKOFF_S = 300
PASS_PRINTS = 8
RUNNING_STATES = (PrintJobState.STARTED, PrintJobState.PRINTING, PrintJobState.PAUSED)


@dataclass(frozen=True, slots=True)
class DuePrint:
    job_id: int
    printer_id: int


@dataclass(frozen=True, slots=True)
class InstalledModel:
    """PrintStash looks at the photos itself, with Obico's model."""


@dataclass(frozen=True, slots=True)
class PassPlan:
    detector: Detector | InstalledModel
    prints: tuple[DuePrint, ...]


@dataclass(frozen=True, slots=True)
class Seen:
    """The detector answered about a photo."""

    score: float
    captured_at: datetime


@dataclass(frozen=True, slots=True)
class Missed:
    """No answer about this print, and why."""

    problem: WatchProblem
    detector_problem: DetectorProblem | None = None


def backoff(failures: int) -> timedelta:
    return timedelta(seconds=min(MAX_BACKOFF_S, SAMPLE_S * 2 ** min(failures, 8)))


def configured_detector(session: Session) -> Detector | InstalledModel | None:
    row = session.get(FailureDetector, FAILURE_DETECTOR_ID)
    if row is None:
        return None
    if row.url is None or row.photo_base_url is None:
        return InstalledModel()
    return Detector(row.url, row.access_token, row.photo_base_url)


def _detector_exists():
    return (
        select(FailureDetector.id)
        .where(FailureDetector.id == FAILURE_DETECTOR_ID)
        .exists()
    )


def _wanted():
    """Printing jobs on live printers with the switch on, while a detector exists."""
    return (
        select(
            func.max(col(PrintJob.id)).label("job_id"),
            col(PrintJob.printer_id).label("printer_id"),
        )
        .join(
            PrinterFailureSettings,
            col(PrinterFailureSettings.printer_id) == col(PrintJob.printer_id),
        )
        .join(Printer, col(Printer.id) == col(PrintJob.printer_id))
        .where(
            _detector_exists(),
            col(PrinterFailureSettings.enabled).is_(True),
            live(Printer),
            live(PrintJob),
            ACTIVE_PRINT_STATE_PREDICATE,
            col(PrintJob.state) == PrintJobState.PRINTING,
        )
        .group_by(col(PrintJob.printer_id))
    )


def _new_prints():
    wanted = _wanted().subquery()
    return select(wanted.c.job_id, wanted.c.printer_id).where(
        ~select(PrintFailureWatch.job_id)
        .where(col(PrintFailureWatch.job_id) == wanted.c.job_id)
        .exists()
    )


def _finished_watches():
    """Watches whose print ended, moved, or is no longer to be watched."""
    watch = PrintFailureWatch
    on_the_printer = select(PrintJob.id).where(
        col(PrintJob.id) == col(watch.job_id),
        col(PrintJob.printer_id) == col(watch.printer_id),
        live(PrintJob),
        col(PrintJob.state).in_(RUNNING_STATES),
    )
    switched_on = select(PrinterFailureSettings.printer_id).where(
        col(PrinterFailureSettings.printer_id) == col(watch.printer_id),
        col(PrinterFailureSettings.enabled).is_(True),
    )
    printer = select(Printer.id).where(
        col(Printer.id) == col(watch.printer_id), live(Printer)
    )
    return select(watch).where(
        or_(
            ~_detector_exists(),
            ~on_the_printer.exists(),
            ~switched_on.exists(),
            ~printer.exists(),
        )
    )


def _watched_printing():
    return (
        select(PrintFailureWatch)
        .join(PrintJob, col(PrintJob.id) == col(PrintFailureWatch.job_id))
        .where(col(PrintJob.state) == PrintJobState.PRINTING)
        .order_by(col(PrintFailureWatch.due_at), col(PrintFailureWatch.job_id))
    )


class WatchSource:
    """One subject for all watched prints, so two passes can never overlap."""

    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if limit <= 0:
            return []
        work = (
            session.exec(_new_prints().limit(1)).first()
            or session.exec(_finished_watches().limit(1)).first()
            or session.exec(
                _watched_printing().where(col(PrintFailureWatch.due_at) <= now).limit(1)
            ).first()
        )
        return [WorkItem(SUBJECT)] if work is not None else []

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        watch = session.exec(
            _watched_printing().where(col(PrintFailureWatch.due_at) > now).limit(1)
        ).first()
        return ensure_utc(watch.due_at) if watch is not None else None


def print_changed(session: Session, printer_id: int) -> None:
    """Look at once when a print starts, resumes or ends on a watched printer."""
    settings = session.get(PrinterFailureSettings, printer_id)
    if settings is not None and settings.enabled:
        nudge_after_commit(session, JobKind.PRINTING_FAILURE_WATCH)


def _end(session: Session, watch: PrintFailureWatch, now: datetime) -> None:
    alert = open_alert(session, watch.job_id)
    if alert is not None:
        alert.state = FailureAlertState.ENDED
        alert.closed_at = now
        session.add(alert)
    session.delete(watch)


def plan_pass(session: Session, *, now: datetime) -> PassPlan | None:
    """Follow prints that started or ended, and reserve the ones due now."""
    for watch in session.exec(_finished_watches()).all():
        _end(session, watch, now)
    for job_id, printer_id in session.exec(_new_prints()).all():
        session.add(PrintFailureWatch(job_id=job_id, printer_id=printer_id, due_at=now))
    session.flush()
    detector = configured_detector(session)
    if detector is None:
        return None
    due = session.exec(
        _watched_printing()
        .where(col(PrintFailureWatch.due_at) <= now)
        .limit(PASS_PRINTS)
    ).all()
    for watch in due:
        watch.due_at = now + timedelta(seconds=SAMPLE_S)
        session.add(watch)
    return PassPlan(
        detector, tuple(DuePrint(watch.job_id, watch.printer_id) for watch in due)
    )


def nothing_watched(session: Session) -> bool:
    return session.exec(select(PrintFailureWatch.job_id).limit(1)).first() is None


def open_alert(session: Session, job_id: int) -> PrintFailureAlert | None:
    return session.exec(
        select(PrintFailureAlert).where(
            PrintFailureAlert.job_id == job_id,
            PrintFailureAlert.state == FailureAlertState.OPEN,
        )
    ).first()


def _record_detector(
    session: Session, problem: DetectorProblem | None, now: datetime
) -> None:
    session.exec(
        update(FailureDetector)
        .where(col(FailureDetector.id) == FAILURE_DETECTOR_ID)
        .values(problem=problem, checked_at=now)
    )


def retry_soon(session: Session, job_id: int, *, now: datetime) -> None:
    """Someone else held the camera; that says nothing about the print."""
    watch = session.get(PrintFailureWatch, job_id)
    if watch is not None:
        watch.due_at = now + timedelta(seconds=BUSY_CAMERA_S)
        session.add(watch)


def record_missed(
    session: Session, job_id: int, missed: Missed, *, now: datetime
) -> None:
    if missed.detector_problem is not None:
        _record_detector(session, missed.detector_problem, now)
    watch = session.get(PrintFailureWatch, job_id)
    if watch is None:
        return
    watch.problem = missed.problem
    watch.failures += 1
    watch.due_at = now + backoff(watch.failures)
    session.add(watch)


def evidence(watch: PrintFailureWatch) -> Evidence:
    return Evidence(watch.watched_s, watch.recent, watch.baseline, watch.dismissals)


def record_seen(session: Session, job_id: int, seen: Seen, *, now: datetime) -> bool:
    """Add one answer to the evidence. ``True`` when it calls for a new alert."""
    _record_detector(session, None, now)
    watch = session.get(PrintFailureWatch, job_id)
    if watch is None:
        return False
    settings = session.get_one(PrinterFailureSettings, watch.printer_id)
    captured_at = ensure_utc(seen.captured_at)
    elapsed = (
        SAMPLE_S
        if watch.observed_at is None
        else max(0.0, (captured_at - ensure_utc(watch.observed_at)).total_seconds())
    )
    current = evidence(watch).observe(seen.score, elapsed_s=elapsed)
    watch.watched_s = current.watched_s
    watch.recent = current.recent
    watch.baseline = current.baseline
    watch.observed_at = captured_at
    watch.problem = None
    watch.failures = 0
    session.add(watch)
    return (
        current.suspicious(settings.sensitivity) and open_alert(session, job_id) is None
    )


def raise_alert(
    session: Session, job_id: int, *, photo_id: int | None, now: datetime
) -> PrintFailureAlert | None:
    """Open the alert and queue its notifications in one transaction."""
    watch = session.get(PrintFailureWatch, job_id)
    job = session.get(PrintJob, job_id)
    if (
        watch is None
        or job is None
        or job.state not in RUNNING_STATES
        or open_alert(session, job_id) is not None
    ):
        return None
    alert = PrintFailureAlert(
        job_id=job_id, printer_id=watch.printer_id, photo_id=photo_id, raised_at=now
    )
    session.add(alert)
    session.flush()
    enqueue_for_event(
        session,
        NotificationEventType.PRINT_FAILURE_SUSPECTED,
        printer_id=watch.printer_id,
        job=job,
        event_context={"photo_id": photo_id, "alert_id": alert.id},
    )
    logger.info(
        "possible print failure job_id=%s printer_id=%s", job_id, watch.printer_id
    )
    return alert


def warming_up(watch: PrintFailureWatch) -> bool:
    return watch.watched_s < WARM_UP_S
