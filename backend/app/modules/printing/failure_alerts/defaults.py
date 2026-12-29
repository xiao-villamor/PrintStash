"""Watch a printer without asking once PrintStash can look by itself.

Someone who installed the model asked for their prints to be watched, so each
printer with a camera starts watched. A printer whose switch was ever set keeps
that choice. With a server the switch stays off until someone turns it on.
"""

from sqlmodel import Session, col, select

from app.db.models import (
    FailureDetector,
    JobKind,
    Printer,
    PrinterCamera,
    PrinterFailureSettings,
)
from app.db.models.failure_alerts import (
    FAILURE_DETECTOR_ID,
    DetectorKind,
    FailureSensitivity,
)
from app.db.scopes import live
from app.modules.work.submission import nudge_after_commit


def watch_printers_with_cameras(session: Session, user_id: int | None) -> None:
    """Turn the switch on where nobody has set it. The caller commits."""
    session.flush()
    detector = session.get(FailureDetector, FAILURE_DETECTOR_ID)
    if detector is None or detector.kind is not DetectorKind.MODEL:
        return
    undecided = session.exec(
        select(PrinterCamera.printer_id)
        .join(Printer, col(Printer.id) == col(PrinterCamera.printer_id))
        .where(
            col(PrinterCamera.enabled).is_(True),
            live(Printer),
            ~select(PrinterFailureSettings.printer_id)
            .where(
                col(PrinterFailureSettings.printer_id) == col(PrinterCamera.printer_id)
            )
            .exists(),
        )
        .distinct()
    ).all()
    if not undecided:
        return
    session.add_all(
        PrinterFailureSettings(
            printer_id=printer_id,
            enabled=True,
            sensitivity=FailureSensitivity.NORMAL,
            updated_by=user_id,
        )
        for printer_id in undecided
    )
    nudge_after_commit(session, JobKind.PRINTING_FAILURE_WATCH)
