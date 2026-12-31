"""The queue's wait for a read of the printer's own history.

On a printer that waits until somebody removes the part, a print may have started
and ended while PrintStash was away. Its part is on the bed, and the printer
already says it is ready. ``mark_unread`` keeps the queue off that printer, and
the read that :mod:`history_sync` makes ends the wait.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from printstash_core.printers import Capability
from sqlalchemy import ColumnElement, DateTime, and_, literal
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import col, select

from app.core.time import utcnow
from app.db.models import Printer, PrinterHistorySync, PrinterProvider
from app.db.scopes import live
from app.db.session import SessionFactory, get_session_factory
from app.modules.printing.printer_provider import PROVIDERS, capabilities_for_provider

READ_WAIT = timedelta(minutes=5)
"""The longest the queue waits for a read that never ends.

A read that fails ends the wait at once.
"""


def history_providers() -> frozenset[PrinterProvider]:
    """Providers whose printers keep a history PrintStash can read."""
    return frozenset(
        provider
        for provider in PROVIDERS
        if capabilities_for_provider(provider).supports(Capability.PRINT_HISTORY)
    )


def mark_unread(factory: SessionFactory, printer_id: int) -> None:
    """Make the queue wait until the history of this printer is read.

    Called before the printer's status can say ready again, because the queue
    acts on that status at once.
    """
    with factory.scoped_session() as session:
        printer = session.get(Printer, printer_id)
        if (
            printer is None
            or not printer.operator_release_required
            or printer.provider not in history_providers()
        ):
            return
        sync = session.get(PrinterHistorySync, printer_id)
        if sync is None:
            sync = PrinterHistorySync(printer_id=printer_id)
        sync.requested_at = utcnow()
        sync.attempted_at = None
        session.add(sync)
        session.commit()


def mark_all_unread() -> None:
    """The same for every such printer, before a process runs the queue.

    The stored status is from before PrintStash stopped, or from a restored
    backup, and may still say ready.
    """
    with get_session_factory().scoped_session() as session:
        insert = (
            sqlite_insert
            if session.get_bind().dialect.name == "sqlite"
            else postgres_insert
        )
        mark = {"requested_at": utcnow().replace(tzinfo=None), "attempted_at": None}
        waits = select(
            col(Printer.id),
            *(literal(value, DateTime()) for value in mark.values()),
        ).where(
            live(Printer),
            col(Printer.operator_release_required).is_(True),
            col(Printer.provider).in_(sorted(history_providers())),
        )
        session.execute(
            insert(PrinterHistorySync)
            .from_select(["printer_id", *mark], waits)
            .on_conflict_do_update(index_elements=["printer_id"], set_=mark)
        )
        session.commit()


def unread(now: datetime) -> ColumnElement[bool]:
    """Whether a printer may hold a part from a print nobody saw.

    A read answers it only if it began after the mark. The wait is bounded, so a
    read that never ends cannot keep the printer from the queue.
    """
    return and_(
        col(Printer.operator_release_required).is_(True),
        col(Printer.provider).in_(sorted(history_providers())),
        col(PrinterHistorySync.attempted_at).is_(None),
        col(PrinterHistorySync.requested_at) > now - READ_WAIT,
    )
