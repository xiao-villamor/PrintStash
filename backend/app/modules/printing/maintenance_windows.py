"""Which printers a planned maintenance window keeps out of work, and until when."""

from collections.abc import Collection
from datetime import datetime

from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import PrinterMaintenanceWindow
from app.db.scopes import live


def active_maintenance_ids(
    session: Session, printer_ids: Collection[int], now: datetime
) -> frozenset[int]:
    if not printer_ids:
        return frozenset()
    query = (
        select(PrinterMaintenanceWindow.printer_id)
        .distinct()
        .where(
            col(PrinterMaintenanceWindow.printer_id).in_(printer_ids),
            live(PrinterMaintenanceWindow),
            PrinterMaintenanceWindow.starts_at <= now,
            PrinterMaintenanceWindow.ends_at > now,
        )
    )
    return frozenset(session.exec(query))


def maintenance_ends(
    session: Session, printer_ids: Collection[int], now: datetime
) -> dict[int, datetime]:
    """When each printer in maintenance takes work again, through joined windows."""
    if not printer_ids:
        return {}
    windows = session.exec(
        select(
            PrinterMaintenanceWindow.printer_id,
            PrinterMaintenanceWindow.starts_at,
            PrinterMaintenanceWindow.ends_at,
        )
        .where(
            col(PrinterMaintenanceWindow.printer_id).in_(printer_ids),
            live(PrinterMaintenanceWindow),
            PrinterMaintenanceWindow.ends_at > now,
        )
        .order_by(col(PrinterMaintenanceWindow.starts_at))
    )
    ends: dict[int, datetime] = {}
    for printer_id, starts_at, ends_at in windows:
        held_until = ends.get(printer_id, ensure_utc(now))
        if ensure_utc(starts_at) <= held_until:
            ends[printer_id] = max(ensure_utc(ends_at), held_until)
    return ends
