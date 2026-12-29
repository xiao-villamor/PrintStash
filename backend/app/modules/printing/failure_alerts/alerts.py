"""What people see of failure alerts, and their "Not a failure"."""

from collections.abc import Collection
from datetime import datetime, timedelta

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    FailureDetector,
    PrinterFailureSettings,
    PrintFailureAlert,
    PrintFailureWatch,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.models.failure_alerts import (
    FAILURE_DETECTOR_ID,
    OPEN_ALERT_PREDICATE,
    FailureAlertState,
    FailureSensitivity,
    WatchProblem,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.printing import cameras
from app.modules.printing.failure_alerts import watches
from app.schemas.failure_alerts import (
    FailureWatchStatus,
    PrinterFailureAlertsRead,
    PrintFailureAlertRead,
)

DELAYED_AFTER = timedelta(minutes=2)
_PROBLEM_STATUS = {
    WatchProblem.NO_CAMERA: FailureWatchStatus.NO_CAMERA,
    WatchProblem.CAMERA_UNAVAILABLE: FailureWatchStatus.CAMERA_UNAVAILABLE,
    WatchProblem.DETECTOR_UNAVAILABLE: FailureWatchStatus.DETECTOR_UNAVAILABLE,
}


def open_alerts(
    session: Session, printer_ids: Collection[int] | None = None
) -> list[tuple[PrintFailureAlert, PrintJob]]:
    """Newest open alerts of prints still on a printer.

    The few open alerts are read before their prints: a single join lets SQLite
    start from the whole print history.
    """
    query = select(PrintFailureAlert).where(OPEN_ALERT_PREDICATE)
    if printer_ids is not None:
        query = query.where(col(PrintFailureAlert.printer_id).in_(printer_ids))
    alerts = session.exec(
        query.order_by(
            col(PrintFailureAlert.raised_at).desc(), col(PrintFailureAlert.id).desc()
        )
    ).all()
    if not alerts:
        return []
    jobs = {
        job.id: job
        for job in session.exec(
            select(PrintJob).where(
                col(PrintJob.id).in_([alert.job_id for alert in alerts]), live(PrintJob)
            )
        )
        if job.state in watches.RUNNING_STATES
    }
    return [(alert, jobs[alert.job_id]) for alert in alerts if alert.job_id in jobs]


def printers_with_alerts(session: Session, printer_ids: Collection[int]) -> set[int]:
    return {alert.printer_id for alert, _ in open_alerts(session, printer_ids)}


def _status(
    settings: PrinterFailureSettings | None,
    watch: PrintFailureWatch | None,
    job: PrintJob | None,
    *,
    has_detector: bool,
    now: datetime,
) -> FailureWatchStatus:
    if not has_detector:
        return FailureWatchStatus.NOT_CONFIGURED
    if settings is None or not settings.enabled:
        return FailureWatchStatus.OFF
    if watch is None or job is None or job.state not in watches.RUNNING_STATES:
        return FailureWatchStatus.IDLE
    if job.state is PrintJobState.PAUSED:
        return FailureWatchStatus.PAUSED
    if watch.problem is not None:
        return _PROBLEM_STATUS[watch.problem]
    if now - ensure_utc(watch.due_at) > DELAYED_AFTER:
        return FailureWatchStatus.DELAYED
    if watches.warming_up(watch):
        return FailureWatchStatus.STARTING
    return FailureWatchStatus.WATCHING


def _may_see_photos(session: Session, user: User, printer_id: int) -> bool:
    try:
        cameras.require_view(session, user, printer_id)
    except OperationError:
        return False
    return True


def read_printer(
    session: Session, user: User, printer_id: int
) -> PrinterFailureAlertsRead:
    settings = session.get(PrinterFailureSettings, printer_id)
    watched = session.exec(
        select(PrintFailureWatch, PrintJob)
        .join(PrintJob, col(PrintJob.id) == col(PrintFailureWatch.job_id))
        .where(PrintFailureWatch.printer_id == printer_id, live(PrintJob))
        .order_by(col(PrintFailureWatch.job_id).desc())
        .limit(1)
    ).first()
    watch, job = watched if watched is not None else (None, None)
    alert = next((alert for alert, _ in open_alerts(session, [printer_id])), None)
    return PrinterFailureAlertsRead(
        enabled=settings is not None and settings.enabled,
        sensitivity=(
            settings.sensitivity if settings is not None else FailureSensitivity.NORMAL
        ),
        status=_status(
            settings,
            watch,
            job,
            has_detector=session.get(FailureDetector, FAILURE_DETECTOR_ID) is not None,
            now=utcnow(),
        ),
        checked_at=watch.observed_at if watch is not None else None,
        alert=_alert(session, user, alert) if alert is not None else None,
    )


def _alert(
    session: Session, user: User, alert: PrintFailureAlert
) -> PrintFailureAlertRead:
    assert alert.id is not None
    visible = _may_see_photos(session, user, alert.printer_id)
    return PrintFailureAlertRead(
        id=alert.id,
        job_id=alert.job_id,
        raised_at=alert.raised_at,
        photo_id=alert.photo_id if visible else None,
    )


def dismiss(session: Session, user: User, printer_id: int, alert_id: int) -> None:
    """Close the alert and ask for stronger evidence during the rest of the print."""
    begin_write(session, immediate=True)
    alert = session.get(PrintFailureAlert, alert_id, with_for_update=True)
    if alert is None or alert.printer_id != printer_id:
        raise OperationError("failure_alert_not_found", kind=ErrorKind.NOT_FOUND)
    if alert.state is not FailureAlertState.OPEN:
        session.rollback()
        return
    alert.state = FailureAlertState.DISMISSED
    alert.closed_at = utcnow()
    alert.dismissed_by = user.id
    session.add(alert)
    watch = session.get(PrintFailureWatch, alert.job_id)
    if watch is not None:
        after = watches.evidence(watch).dismiss()
        watch.baseline = after.baseline
        watch.dismissals = after.dismissals
        session.add(watch)
    session.commit()
