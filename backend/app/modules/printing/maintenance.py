"""Planned maintenance windows and the maintenance log of a printer."""

from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    PrinterMaintenanceLog,
    PrinterMaintenanceWindow,
    User,
)
from app.db.scopes import live
from app.modules.printing.fleet import FleetError, require_printer
from app.schemas.fleet import (
    MaintenanceLogCreate,
    MaintenanceLogUpdate,
    MaintenanceWindowCreate,
    MaintenanceWindowUpdate,
)


def create_maintenance_window(
    session: Session,
    printer_id: int,
    payload: MaintenanceWindowCreate,
    current_user: User,
) -> PrinterMaintenanceWindow:
    row = add_maintenance_window(session, printer_id, payload, current_user)
    session.commit()
    session.refresh(row)
    return row


def add_maintenance_window(
    session: Session,
    printer_id: int,
    payload: MaintenanceWindowCreate,
    current_user: User,
) -> PrinterMaintenanceWindow:
    require_printer(session, printer_id)
    row = PrinterMaintenanceWindow(
        printer_id=printer_id,
        starts_at=payload.starts_at,
        ends_at=payload.ends_at,
        reason=payload.reason,
        created_by=current_user.id,
        updated_by=current_user.id,
    )
    session.add(row)
    return row


def list_maintenance_windows(
    session: Session, printer_id: int
) -> list[PrinterMaintenanceWindow]:
    require_printer(session, printer_id)
    return list(
        session.exec(
            select(PrinterMaintenanceWindow)
            .where(
                PrinterMaintenanceWindow.printer_id == printer_id,
                live(PrinterMaintenanceWindow),
            )
            .order_by(
                col(PrinterMaintenanceWindow.starts_at),
                col(PrinterMaintenanceWindow.id),
            )
        ).all()
    )


def update_maintenance_window(
    session: Session,
    printer_id: int,
    window_id: int,
    payload: MaintenanceWindowUpdate,
    current_user: User,
) -> PrinterMaintenanceWindow:
    row = session.get(PrinterMaintenanceWindow, window_id)
    if row is None or row.printer_id != printer_id or row.deleted_at is not None:
        raise FleetError("maintenance_window_not_found")
    starts_at = payload.starts_at or ensure_utc(row.starts_at)
    ends_at = payload.ends_at or ensure_utc(row.ends_at)
    if ends_at <= starts_at:
        raise FleetError("maintenance_window_invalid")
    row.starts_at = starts_at
    row.ends_at = ends_at
    if "reason" in payload.model_fields_set:
        row.reason = payload.reason
    row.updated_by = current_user.id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def delete_maintenance_window(
    session: Session, printer_id: int, window_id: int, current_user: User
) -> None:
    row = session.get(PrinterMaintenanceWindow, window_id)
    if row is None or row.printer_id != printer_id or row.deleted_at is not None:
        raise FleetError("maintenance_window_not_found")
    row.deleted_at = utcnow()
    row.deleted_by = current_user.id
    row.updated_by = current_user.id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()


def create_maintenance_log(
    session: Session,
    printer_id: int,
    payload: MaintenanceLogCreate,
    current_user: User,
) -> PrinterMaintenanceLog:
    require_printer(session, printer_id)
    row = PrinterMaintenanceLog(
        printer_id=printer_id,
        performed_at=payload.performed_at or utcnow(),
        category=payload.category.strip(),
        note=payload.note.strip(),
        counter_value=payload.counter_value,
        counter_unit=payload.counter_unit,
        created_by=current_user.id,
        updated_by=current_user.id,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def list_maintenance_log(
    session: Session, printer_id: int
) -> list[PrinterMaintenanceLog]:
    require_printer(session, printer_id)
    return list(
        session.exec(
            select(PrinterMaintenanceLog)
            .where(
                PrinterMaintenanceLog.printer_id == printer_id,
                live(PrinterMaintenanceLog),
            )
            .order_by(
                col(PrinterMaintenanceLog.performed_at).desc(),
                col(PrinterMaintenanceLog.id).desc(),
            )
        ).all()
    )


def update_maintenance_log(
    session: Session,
    printer_id: int,
    log_id: int,
    payload: MaintenanceLogUpdate,
    current_user: User,
) -> PrinterMaintenanceLog:
    row = session.get(PrinterMaintenanceLog, log_id)
    if row is None or row.printer_id != printer_id or row.deleted_at is not None:
        raise FleetError("maintenance_log_not_found")
    for field in (
        "performed_at",
        "category",
        "note",
        "counter_value",
        "counter_unit",
    ):
        if field in payload.model_fields_set:
            value = getattr(payload, field)
            if isinstance(value, str):
                value = value.strip()
            setattr(row, field, value)
    row.updated_by = current_user.id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def delete_maintenance_log(
    session: Session, printer_id: int, log_id: int, current_user: User
) -> None:
    row = session.get(PrinterMaintenanceLog, log_id)
    if row is None or row.printer_id != printer_id or row.deleted_at is not None:
        raise FleetError("maintenance_log_not_found")
    row.deleted_at = utcnow()
    row.deleted_by = current_user.id
    row.updated_by = current_user.id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
