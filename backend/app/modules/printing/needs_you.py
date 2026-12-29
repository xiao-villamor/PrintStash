"""Tell a person that a printer, or a print meant for it, waits for them.

Each function is part of the transaction that records the change it reports, so
one incident sends one notice however often the printer repeats itself.
"""

from collections.abc import Collection, Mapping
from types import MappingProxyType

from printstash_core.notifications import PrinterNeed
from printstash_core.printers import PrintStage
from printstash_core.printers.bambu_faults import FaultCause, stopping_fault
from sqlmodel import Session, col, func, select

from app.db.models import (
    NotificationEventType,
    OperatorGateState,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
)
from app.db.scopes import live
from app.modules.notifications.notifications import enqueue_for_event

_CAUSES: Mapping[object, str] = MappingProxyType(
    {
        PrintStage.PAUSED_BY_FILE: "the G-code asked for it",
        PrintStage.PAUSED_FILAMENT_RUNOUT: "the filament ran out",
        PrintStage.PAUSED_COVER_OPEN: "the cover is open",
        PrintStage.PAUSED_NOZZLE_TEMPERATURE: "nozzle temperature fault",
        PrintStage.PAUSED_BED_TEMPERATURE: "bed temperature fault",
        PrintStage.PAUSED_CHAMBER_TEMPERATURE: "chamber temperature fault",
        PrintStage.PAUSED_SKIPPED_STEP: "a motor skipped steps",
        PrintStage.PAUSED_AMS_DISCONNECTED: "the AMS is disconnected",
        PrintStage.PAUSED_FAN: "a fan runs too slowly",
        PrintStage.PAUSED_NOZZLE_COVERED: "filament covers the nozzle",
        PrintStage.PAUSED_CUTTER: "the filament cutter failed",
        PrintStage.PAUSED_FIRST_LAYER: "the first layer looks wrong",
        PrintStage.PAUSED_NOZZLE_CLOGGED: "the nozzle is clogged",
    }
)
_FAULTS: Mapping[FaultCause | None, str] = MappingProxyType(
    {
        FaultCause.BED_TEMPERATURE_SENSOR: "the bed temperature sensor reads wrong",
        FaultCause.FILAMENT_NOT_FED: "the AMS could not feed the filament",
        FaultCause.FILAMENT_RUNOUT: "the filament ran out",
        FaultCause.WRONG_BUILD_PLATE: (
            "the build plate is not the one the file was sliced for"
        ),
    }
)


def _tell(
    session: Session, job: PrintJob, need: PrinterNeed, **details: object
) -> None:
    enqueue_for_event(
        session,
        NotificationEventType.PRINTER_NEEDS_YOU,
        printer_id=job.printer_id,
        job=job,
        event_context={"need": need.value, **details},
    )


def paused(
    session: Session, job: PrintJob, print_stats: Mapping[str, object], *, asked: bool
) -> None:
    """A running print stopped, unless a person paused it at the printer or here.

    ``asked`` says that somebody pressed Pause in PrintStash. A cause named by the
    printer is still news, whether by its stage or by the error of the print.
    """
    stage = print_stats.get("stage")
    if stage == PrintStage.PAUSED_BY_USER:
        return
    cause = _CAUSES.get(stage)
    if cause is not None:
        _tell(
            session,
            job,
            PrinterNeed.PAUSED,
            cause=cause,
            stage=PrintStage(stage).value,
        )
        return
    printer = session.get(Printer, job.printer_id)
    fault = (
        stopping_fault(print_stats.get("message"))
        if printer is not None and printer.provider is PrinterProvider.BAMBU_LAN
        else None
    )
    if fault is not None:
        code, known = fault
        _tell(
            session,
            job,
            PrinterNeed.PAUSED,
            cause=_FAULTS.get(known),
            fault=None if known is None else known.value,
            fault_code=code,
        )
    elif not asked:
        _tell(session, job, PrinterNeed.PAUSED, cause=None)


def bed_occupied(session: Session, job: PrintJob) -> None:
    """The ended ``job`` keeps the bed while other prints wait for this printer."""
    if job.operator_gate_state is not OperatorGateState.PENDING:
        return
    waiting = session.exec(
        select(func.count(col(PrintJob.id))).where(
            PrintJob.state == PrintJobState.QUEUED,
            PrintJob.printer_id == job.printer_id,
            PrintJob.routing_strategy == RoutingStrategy.MANUAL,
            col(PrintJob.hold_reason).is_(None),
            live(PrintJob),
        )
    ).one()
    if waiting:
        _tell(session, job, PrinterNeed.RELEASE_BED, waiting=waiting)


def held(session: Session, job_ids: Collection[int | None]) -> None:
    """The prints that were just put on hold. The copies of a batch tell once."""
    if not job_ids:
        return
    told: set[int] = set()
    for job in session.exec(
        select(PrintJob)
        .where(col(PrintJob.id).in_(job_ids), col(PrintJob.hold_reason).is_not(None))
        .order_by(col(PrintJob.id))
        .execution_options(populate_existing=True)
    ).all():
        if job.batch_id is not None and job.batch_id in told:
            continue
        if job.batch_id is not None:
            told.add(job.batch_id)
        _tell(session, job, PrinterNeed.PRINT_HELD)
