"""The printer where the last attempt at a file failed, for the print dialogs."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_
from sqlmodel import Session, col, select

from app.db.models import Printer, PrintJob, PrintJobState
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.types import AttemptOutcome
from app.db.scopes import live
from app.modules.analytics.print_facts import print_outcome
from app.modules.printing.production_attempts import attempt_outcome
from app.modules.printing.sent_files import is_print


@dataclass(frozen=True)
class FailedPrinter:
    id: int
    name: str


@dataclass(frozen=True)
class FailedDestination:
    """``printer`` is None when it was removed or the reader may not see it."""

    printer: FailedPrinter | None


@dataclass(frozen=True)
class _Attempt:
    at: datetime
    printer_id: int | None
    failed: bool


def _last_job(session: Session, file_id: int) -> _Attempt | None:
    at = func.coalesce(
        PrintJob.finished_at,
        PrintJob.started_at,
        PrintJob.start_requested_at,
        PrintJob.created_at,
    )
    row = session.exec(
        select(at, PrintJob.printer_id, PrintJob.printer_name, print_outcome())
        .where(
            PrintJob.file_id == file_id,
            live(PrintJob),
            col(PrintJob.state) != PrintJobState.QUEUED,
            or_(is_print(), col(PrintJob.state) != PrintJobState.COMPLETED),
        )
        .order_by(at.desc(), col(PrintJob.id).desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    ended, printer_id, printer_name, outcome = row
    named = printer_id is not None or printer_name is not None
    return _Attempt(ended, printer_id, named and outcome == PrintJobState.FAILED)


def _last_retried(session: Session, file_id: int) -> _Attempt | None:
    """The newest execution whose job has since been queued again."""
    at = func.coalesce(ProductionAttempt.finished_at, ProductionAttempt.created_at)
    row = session.exec(
        select(
            at,
            ProductionAttempt.printer_id,
            ProductionAttempt.state,
            ProductionAttempt.error,
        )
        .join(PrintJob, col(PrintJob.id) == col(ProductionAttempt.job_id))
        .where(
            PrintJob.file_id == file_id,
            live(PrintJob),
            ~col(ProductionAttempt.is_current),
        )
        .order_by(at.desc(), col(ProductionAttempt.id).desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    ended, printer_id, state, error = row
    failed = attempt_outcome(state, error) is AttemptOutcome.FAILED
    return _Attempt(ended, printer_id, failed)


def read_failed_destination(
    session: Session, file_id: int, visible_printers: Collection[int]
) -> FailedDestination | None:
    """Where a file last failed, or None when its last attempt did not fail.

    A finished upload is no print and a queued job has not been tried, so neither
    clears an earlier failure. The printer is named only if it is one of
    ``visible_printers``.
    """
    attempts = [
        attempt
        for attempt in (_last_job(session, file_id), _last_retried(session, file_id))
        if attempt is not None
    ]
    last = max(attempts, key=lambda attempt: attempt.at, default=None)
    if last is None or not last.failed:
        return None
    printer = (
        session.get(Printer, last.printer_id)
        if last.printer_id in visible_printers
        else None
    )
    if printer is None or printer.id is None:
        return FailedDestination(None)
    return FailedDestination(FailedPrinter(printer.id, printer.name))
