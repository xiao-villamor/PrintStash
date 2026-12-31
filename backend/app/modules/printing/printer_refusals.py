"""Printers that cannot start prints, and printers that refuse commands.

A refusal is about the printer, not the job. Without a pause the queue would
upload and fail every job that follows.
"""

from __future__ import annotations

from printstash_core.printers import PrintCommandFailure
from printstash_core.printers.bambu_answers import CommandRefusal
from printstash_core.printers.bambu_controls import ControlRefusal
from printstash_core.printers.bambu_families import StartBlock, start_block
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import Printer, PrinterProvider, PrinterStatus, PrintJob
from app.modules.printing import dispatch_leases, production_attempts
from app.modules.printing.dispatch_readiness import (
    REFUSED_BY_THE_PRINTER,
    proves_no_start,
)


def start_block_of(printer: Printer) -> StartBlock | None:
    """Why PrintStash never starts prints on this printer."""
    if printer.provider != PrinterProvider.BAMBU_LAN:
        return None
    return start_block(printer.bambu_serial or "")


def _never_sent(code: str) -> bool:
    return code in ControlRefusal or code == PrintCommandFailure.IN_PROGRESS


def failure_status(code: str) -> int:
    """409 for a command that was never sent, 502 for one that failed or may not have."""
    return 409 if _never_sent(code) else 502


def was_refused(code: str) -> bool:
    """Whether the printer certainly did not act on a control with this error."""
    return _never_sent(code) or code == REFUSED_BY_THE_PRINTER


def require_startable(printer: Printer) -> None:
    if (block := start_block_of(printer)) is not None:
        raise OperationError(block.value, kind=ErrorKind.CONFLICT)


def reports_an_error(printer: Printer) -> bool:
    """Whether an error a person must clear is all that keeps this printer from work.

    ``last_error`` says why PrintStash cannot talk to it, which nobody clears there.
    """
    return (
        printer.status is PrinterStatus.ERROR
        and printer.last_error is None
        and not printer.drain_mode
        and start_block_of(printer) is None
    )


def waiting_reason(printer: Printer) -> str:
    """Why a queued job waits for this printer."""
    if (block := start_block_of(printer)) is not None:
        return block.value
    if printer.drain_mode and printer.drain_reason in CommandRefusal:
        return CommandRefusal(printer.drain_reason).value
    return "printer_unavailable"


def fail_dispatch(
    session: Session, attempt: dispatch_leases.DispatchAttempt, code: str
) -> None:
    """Settle a queued job's failed start and stop routing to a refusing printer."""
    printer_id = session.exec(
        select(col(PrintJob.printer_id)).where(PrintJob.id == attempt.job_id)
    ).one_or_none()
    refused = code in CommandRefusal and printer_id is not None
    if refused:
        production_attempts.lock_printer(session, printer_id)
    failed = dispatch_leases.fail(
        session,
        attempt,
        code,
        queued=True,
        definitely_not_started=proves_no_start(code),
    )
    if not failed or not refused:
        return
    printer = session.get_one(Printer, printer_id, populate_existing=True)
    if printer.drain_mode:
        return
    now = utcnow()
    printer.drain_mode = True
    printer.drain_reason = code
    printer.drain_updated_at = now
    printer.updated_at = now
    session.add(printer)
