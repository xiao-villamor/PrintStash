"""Tell a person that a printer, or a print meant for it, waits for them.

Each function is part of the transaction that records the change it reports, so
one incident sends one notice however often the printer repeats itself.
"""

from collections.abc import Collection, Mapping
from types import MappingProxyType

from printstash_core.notifications import PrinterNeed
from printstash_core.printers import PrintStage, bambu_faults, elegoo_faults
from printstash_core.printers.faults import FaultCause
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
        PrintStage.PAUSED_NO_FLOW: "no filament flows",
        PrintStage.PAUSED_BY_PRINTER: "the printer paused it by itself",
    }
)
_FAULTS: Mapping[FaultCause, str] = MappingProxyType(
    {
        FaultCause.BED_TEMPERATURE_SENSOR: "the bed temperature sensor reads wrong",
        FaultCause.FILAMENT_NOT_FED: "the AMS could not feed the filament",
        FaultCause.FILAMENT_RUNOUT: "the filament ran out",
        FaultCause.WRONG_BUILD_PLATE: (
            "the build plate is not the one the file was sliced for"
        ),
        FaultCause.BED_NOT_HEATING: "the bed does not heat",
        FaultCause.NOZZLE_NOT_HEATING: "the nozzle does not heat",
        FaultCause.NOZZLE_TEMPERATURE_SENSOR: "the nozzle temperature sensor failed",
        FaultCause.CHAMBER_TEMPERATURE_SENSOR: "the chamber temperature sensor failed",
        FaultCause.Z_MOTOR: "the Z motor failed",
        FaultCause.LEVELING_SENSOR: "the leveling sensor failed",
        FaultCause.LEVELING_FAILED: "the bed leveling failed",
        FaultCause.MAINBOARD_FAN: "the main board fan failed",
        FaultCause.HOTEND_FAN: "the hotend fan failed",
        FaultCause.PART_FAN: "the part cooling fan failed",
        FaultCause.AUXILIARY_FAN: "the auxiliary fan failed",
        FaultCause.CHAMBER_FAN: "the chamber fan failed",
        FaultCause.TOOLHEAD_COVER_OFF: "the front cover of the tool head is off",
        FaultCause.TOOLHEAD_DISCONNECTED: "the tool head does not answer",
        FaultCause.AIR_VENT: "the air vent does not move",
        FaultCause.FILAMENT_NOT_LOADED: "the filament did not load",
        FaultCause.FILAMENT_STATION_JAM: "the filament is stuck in the material station",
        FaultCause.FILAMENT_NOT_EXTRUDING: "no filament comes out of the nozzle",
        FaultCause.FILAMENT_STUCK: "the filament is stuck in the tool head",
        FaultCause.FILAMENT_CUTTER: "the filament cutter failed",
        FaultCause.CLOUD_UNREACHABLE: "the printer cannot reach the maker's cloud",
        FaultCause.FILE_DAMAGED: "the print file is damaged",
        FaultCause.FILE_FOR_ANOTHER_PRINTER: "the file was sliced for another printer",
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


def _stopping_fault(
    printer: Printer | None, message: object, *, asked: bool
) -> tuple[str, FaultCause | None] | None:
    """What the maker of ``printer`` means by the error its print stopped with.

    An Elegoo gives the problems it has, also those a print goes on with, so its code
    explains no pause that somebody ``asked`` for.
    """
    if printer is None:
        return None
    if printer.provider is PrinterProvider.BAMBU_LAN:
        return bambu_faults.stopping_fault(message)
    if printer.provider is PrinterProvider.ELEGOO_CENTAURI and not asked:
        carbon_2 = printer.provider_variant == "elegoo_centauri_carbon_2"
        return elegoo_faults.stopping_fault(message, carbon_2=carbon_2)
    return None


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
    fault = _stopping_fault(printer, print_stats.get("message"), asked=asked)
    if fault is not None:
        code, known = fault
        _tell(
            session,
            job,
            PrinterNeed.PAUSED,
            cause=None if known is None else _FAULTS[known],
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
