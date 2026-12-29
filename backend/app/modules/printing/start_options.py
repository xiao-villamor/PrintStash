"""Keep the start options a person chose until the printer starts the job."""

from collections.abc import Mapping

from printstash_core.printers.bambu_families import start_options
from printstash_core.printers.bambu_start_options import (
    START_OPTION_UNSUPPORTED,
    StartOption,
)
from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobStartOption,
    RoutingStrategy,
)
from app.db.stored_ids import stored_id


def supported_by(printer: Printer | None) -> frozenset[StartOption]:
    if printer is None or printer.provider != PrinterProvider.BAMBU_LAN:
        return frozenset()
    return start_options(printer.bambu_serial or "")


def validate(
    printer: Printer | None,
    plate_index: int | None,
    chosen: Mapping[StartOption, bool],
    strategy: RoutingStrategy = RoutingStrategy.MANUAL,
) -> None:
    """Refuse options for anything but a sliced project on one known printer."""
    if chosen and (
        plate_index is None
        or strategy != RoutingStrategy.MANUAL
        or not chosen.keys() <= supported_by(printer)
    ):
        raise OperationError(START_OPTION_UNSUPPORTED, kind=ErrorKind.CONFLICT)


def choose(session: Session, job: PrintJob, chosen: Mapping[StartOption, bool]) -> None:
    session.add_all(
        PrintJobStartOption(job_id=stored_id(job), option=option, enabled=enabled)
        for option, enabled in chosen.items()
    )


def chosen_for(session: Session, job_id: int) -> dict[StartOption, bool]:
    rows = session.exec(
        select(PrintJobStartOption).where(col(PrintJobStartOption.job_id) == job_id)
    )
    return {row.option: row.enabled for row in rows}


def keep_supported(session: Session, job: PrintJob) -> None:
    """Drop the choices that a job's new destination cannot carry out."""
    manual = job.routing_strategy == RoutingStrategy.MANUAL and job.printer_id
    printer = session.get(Printer, job.printer_id) if manual else None
    session.execute(
        delete(PrintJobStartOption).where(
            col(PrintJobStartOption.job_id) == stored_id(job),
            col(PrintJobStartOption.option).not_in(supported_by(printer)),
        )
    )
