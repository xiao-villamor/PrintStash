"""Announce something about a print in the words the app uses for that print.

The raw fields of a notice are a contract with webhook receivers, so what is said
here goes beside them. Only administrators manage channels, and a channel already
gets the name of the Model, so the name of its file reaches nobody new.
"""

from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType

from printstash_core.printers.faults import FaultCause, FaultPart
from sqlalchemy import and_, func, or_, select
from sqlmodel import Session, col

from app.core.time import ensure_utc
from app.db.models import (
    SENTINEL_MODEL_HASH,
    Model,
    NotificationEventType,
    Printer,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN, PROVIDER_JOB_DISAPPEARED
from app.db.scopes import live
from app.modules.identity.printer_rbac import accessible_printer_ids
from app.modules.notifications.notifications import enqueue_for_event
from app.modules.printing import job_names, printer_faults
from app.schemas.print_alerts import PrintAlert, PrintAlertPage

_UNSEEN_ENDS = frozenset({DISPATCH_OUTCOME_UNKNOWN, PROVIDER_JOB_DISAPPEARED})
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
_PARTS: Mapping[FaultPart, str] = MappingProxyType(
    {
        FaultPart.MOTION: "the motion system",
        FaultPart.MAINBOARD: "the main board",
        FaultPart.AMS: "the AMS",
        FaultPart.TOOLHEAD: "the tool head",
        FaultPart.CAMERA: "the camera",
    }
)


def fault_details(fault: printer_faults.StoppingFault) -> dict[str, object]:
    """The code of a printer and what it means, for a notice."""
    return {
        "cause": None if fault.cause is None else _FAULTS[fault.cause],
        "fault": None if fault.cause is None else fault.cause.value,
        "fault_code": fault.code,
    }


def _ending(session: Session, job: PrintJob) -> dict[str, object]:
    fault = printer_faults.recorded_fault(session.get(Printer, job.printer_id), job)
    details: dict[str, object] = {"outcome_unknown": job.error in _UNSEEN_ENDS}
    if fault is not None:
        part = None if fault.part is None else _PARTS[fault.part]
        details |= {**fault_details(fault), "fault_part": part}
    return details


def tell(
    session: Session,
    event: NotificationEventType,
    job: PrintJob,
    *,
    photo_owed: bool = False,
    details: Mapping[str, object] = MappingProxyType({}),
) -> None:
    """Queue ``event`` about ``job`` in the caller's transaction."""
    file = job_names.job_files(session, None, [job]).get(job.file_id)
    context: dict[str, object] = {"display_name": job_names.display_name(job, file)}
    model = session.get(Model, job.model_id)
    if model is not None and model.hash == SENTINEL_MODEL_HASH:
        context["model_name"] = None
    if event is NotificationEventType.PRINT_FAILED:
        context |= _ending(session, job)
    enqueue_for_event(
        session,
        event,
        printer_id=job.printer_id,
        job=job,
        event_context={**context, **details},
        photo_owed=photo_owed,
    )


def alerts_since(
    session: Session, user: User, after: datetime, after_job_id: int, limit: int
) -> PrintAlertPage:
    boundary = ensure_utc(after).replace(tzinfo=None)
    finished = col(PrintJob.finished_at)
    job_id = col(PrintJob.id)
    rows = (
        session.execute(
            select(
                job_id.label("job_id"),
                col(Printer.id).label("printer_id"),
                col(Printer.name).label("printer_name"),
                finished,
                col(PrintJob.state),
                func.coalesce(col(PrintJob.error).in_(_UNSEEN_ENDS), False).label(
                    "outcome_unknown"
                ),
            )
            .join(Printer, col(Printer.id) == col(PrintJob.printer_id))
            .where(
                live(PrintJob),
                live(Printer),
                col(PrintJob.printer_id).in_(accessible_printer_ids(session, user)),
                col(PrintJob.state).in_(
                    [
                        PrintJobState.COMPLETED,
                        PrintJobState.FAILED,
                        PrintJobState.CANCELLED,
                    ]
                ),
                finished >= boundary,
                or_(
                    finished > boundary,
                    and_(finished == boundary, job_id > after_job_id),
                ),
            )
            .order_by(finished, job_id)
            .limit(limit + 1)
        )
        .mappings()
        .all()
    )
    return PrintAlertPage(
        alerts=[PrintAlert.model_validate(row) for row in rows[:limit]],
        has_more=len(rows) > limit,
    )
