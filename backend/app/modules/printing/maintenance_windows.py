"""Which printers a planned maintenance window keeps out of work right now."""

from collections.abc import Collection
from datetime import datetime

from sqlmodel import Session, col, select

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
