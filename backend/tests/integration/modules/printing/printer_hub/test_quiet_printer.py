"""A connected printer that reports nothing new still shows its last report, dated.

An idle Bambu printer can stay silent for a long time. Whoever opens its page then
gets the last report with its real age, never a report presented as new.
"""

from datetime import timedelta

import pytest

from app.core.time import utcnow
from app.db.models import PrinterProvider
from tests.factories.printers import record_observation

QUIET = timedelta(minutes=3)


@pytest.fixture
def quiet_printer(hub, make_printer, db_session):
    """Connected, with its only report three minutes ago."""
    printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
    snapshot = {"print_stats": {"state": "standby"}}
    record_observation(db_session, printer, snapshot, received=utcnow() - QUIET)
    hub._status_connections[printer.id] = object()
    hub.snapshots[printer.id] = snapshot
    return printer


async def _opened(hub, printer) -> list[dict]:
    frames: list[dict] = []

    async def receive(frame: dict) -> None:
        frames.append(frame)

    await hub.attach(printer.id, receive)
    return frames


@pytest.mark.asyncio
class TestQuietPrinter:
    async def test_a_connected_printer_replays_its_dated_report(
        self, hub, quiet_printer
    ):
        (frame,) = await _opened(hub, quiet_printer)

        assert frame["type"] == "snapshot"
        assert frame["data"] == {"print_stats": {"state": "standby"}}
        assert frame["age_s"] >= QUIET.total_seconds()

    async def test_a_lost_connection_does_not_replay_an_old_report(
        self, hub, quiet_printer
    ):
        del hub._status_connections[quiet_printer.id]

        assert await _opened(hub, quiet_printer) == []

    async def test_a_connection_without_a_report_does_not_replay_an_old_one(
        self, hub, quiet_printer
    ):
        del hub.snapshots[quiet_printer.id]

        assert await _opened(hub, quiet_printer) == []

    async def test_an_edited_printer_does_not_replay_its_previous_report(
        self, hub, quiet_printer, db_session
    ):
        quiet_printer.edit_version += 1
        db_session.add(quiet_printer)
        db_session.commit()

        assert await _opened(hub, quiet_printer) == []
