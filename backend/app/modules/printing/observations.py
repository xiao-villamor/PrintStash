"""Last provider evidence shared by Fleet, printer status and socket replays."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import TypeAdapter
from sqlalchemy import delete, or_
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import Printer, PrinterObservation, PrinterStatus
from app.db.scopes import live


@dataclass(frozen=True)
class LivePrintObservation:
    status: PrinterStatus
    job_id: int | None
    observed_at: datetime
    progress: float | None
    estimated_finish_at: datetime | None


_SNAPSHOT = TypeAdapter(dict)
_ACTIVE = TypeAdapter(LivePrintObservation)
# Never resurrect indefinitely cached telemetry after losing a subscription.
_FRESH = timedelta(minutes=2)


def record(
    session: Session,
    printer_id: int,
    snapshot: dict,
    active: LivePrintObservation | None,
    *,
    received: datetime,
    version: int,
    epoch: str,
) -> None:
    """Only newer evidence from the current printer configuration may win.

    A row dated ahead of the clock was written before the clock was set back, so it
    is older than whatever arrives now.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    insert = (
        pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    )
    values = dict(
        edit_epoch=epoch,
        edit_version=version,
        observed_at=received,
        snapshot=json.loads(_SNAPSHOT.dump_json(snapshot)),
        active_print=_ACTIVE.dump_python(active, mode="json") if active else None,
    )
    statement = insert(PrinterObservation).values(printer_id=printer_id, **values)
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[col(PrinterObservation.printer_id)],
            set_=values,
            where=or_(
                col(PrinterObservation.observed_at) < received,
                col(PrinterObservation.observed_at) > utcnow(),
            ),
        )
    )
    session.commit()


def clear(session: Session, printer_id: int) -> None:
    session.execute(
        delete(PrinterObservation).where(
            col(PrinterObservation.printer_id) == printer_id
        )
    )
    session.commit()


def _reported(ids: set[int]):
    return (
        col(PrinterObservation.printer_id).in_(ids),
        col(PrinterObservation.observed_at) <= utcnow() + _FRESH,
        col(PrinterObservation.printer_id) == col(Printer.id),
        col(PrinterObservation.edit_version) == col(Printer.edit_version),
        col(PrinterObservation.edit_epoch) == Printer.edit_epoch,
        live(Printer),
    )


def _current(ids: set[int]):
    return (
        *_reported(ids),
        col(PrinterObservation.observed_at) >= utcnow() - _FRESH,
    )


def snapshots(session: Session, ids: set[int]) -> dict[int, dict]:
    if not ids:
        return {}
    return {
        key: dict(value)
        for key, value in session.exec(
            select(PrinterObservation.printer_id, PrinterObservation.snapshot).where(
                *_current(ids)
            )
        )
    }


def latest(
    session: Session, printer_id: int, *, connected: bool
) -> tuple[dict, datetime] | None:
    """The last snapshot of one printer and when the printer reported it.

    A connected printer may have had nothing new to report for a long time, so its
    last report still stands. Without a connection only a recent one does.
    """
    scope = _reported({printer_id}) if connected else _current({printer_id})
    row = session.exec(
        select(PrinterObservation.snapshot, PrinterObservation.observed_at).where(
            *scope
        )
    ).first()
    return None if row is None else (dict(row[0]), row[1])


def active_prints(session: Session, ids: set[int]) -> dict[int, LivePrintObservation]:
    if not ids:
        return {}
    rows = session.exec(
        select(PrinterObservation.printer_id, PrinterObservation.active_print).where(
            *_current(ids)
        )
    )
    return {
        key: _ACTIVE.validate_python(value) for key, value in rows if value is not None
    }
