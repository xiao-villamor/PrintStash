"""The newest report is shown even if the server's clock goes back.

A Raspberry Pi has no battery clock. It starts with the time it last saved and
corrects it later, so a report can carry an earlier time than the one before it.
"""

from datetime import datetime, timedelta

import pytest

from app.core.time import utcnow
from app.db.models import PrinterProvider
from app.db.stored_ids import stored_id
from app.modules.printing import observations, printer_hub
from app.modules.printing.printer_hub import PrinterHub
from tests.factories.printers import record_observation

SET_BACK = timedelta(hours=2)


class Clock:
    def __init__(self) -> None:
        self.now: datetime = utcnow()

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(printer_hub, "utcnow", clock)
    monkeypatch.setattr(observations, "utcnow", clock)
    return clock


@pytest.mark.asyncio
class TestClockSetBack:
    async def _report(self, hub, printer, temperature: int) -> None:
        await hub._handle_status(
            printer.id,
            {"extruder": {"temperature": temperature}},
            provider=printer.provider,
        )

    def _shown(self, session, printer) -> object:
        session.expire_all()
        snapshot = observations.snapshots(session, {stored_id(printer)})
        return snapshot[stored_id(printer)]["extruder"]["temperature"]

    @pytest.mark.parametrize("restarted", [False, True], ids=["running", "restarted"])
    async def test_the_next_report_replaces_the_last_one(
        self, hub, make_printer, db_session, clock, restarted
    ):
        printer = make_printer(provider=PrinterProvider.MOONRAKER)
        await self._report(hub, printer, 200)

        clock.now -= SET_BACK
        if restarted:
            hub = PrinterHub()
        for temperature in (210, 215):
            clock.now += timedelta(seconds=1)
            await self._report(hub, printer, temperature)

            assert self._shown(db_session, printer) == temperature

    async def test_a_report_dated_ahead_is_not_shown_as_current(
        self, hub, make_printer, db_session, clock
    ):
        printer = make_printer(provider=PrinterProvider.MOONRAKER)
        await self._report(hub, printer, 200)

        clock.now -= SET_BACK

        assert observations.snapshots(db_session, {stored_id(printer)}) == {}

    async def test_a_late_report_does_not_replace_a_newer_one(
        self, make_printer, db_session, clock
    ):
        printer = make_printer(provider=PrinterProvider.MOONRAKER)
        record_observation(
            db_session,
            printer,
            {"extruder": {"temperature": 210}},
            received=clock.now,
        )

        record_observation(
            db_session,
            printer,
            {"extruder": {"temperature": 200}},
            received=clock.now - timedelta(seconds=1),
        )

        assert self._shown(db_session, printer) == 210
