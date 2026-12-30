"""What a printer said last is what stays written.

Every report is written from worker threads. A report overtaken by the next one,
or left writing after its connection was closed, would put an old state back and
keep it until something else happens at the printer.
"""

import asyncio
import threading
from functools import partial

import pytest

from app.db.models import Printer, PrinterProvider, PrinterStatus
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from tests.fakes.mock_bambu import make_mqtt_factory
from tests.fakes.print_sim import PrintSim

OVERTAKING_SECONDS = 0.5
WAIT_SECONDS = 5


class SlowWrite:
    """Holds one status write long enough for whatever could overtake it."""

    def __init__(self, hub, status):
        self._write, self._status = hub._mark_status_db, status
        self.overtaken = threading.Event()
        self.held = threading.Event()
        self.order = []

    def __call__(self, printer_id, status, error, interval=None):
        slow = status is self._status and not self.held.is_set()
        if slow:
            self.held.set()
            self.overtaken.wait(OVERTAKING_SECONDS)
        self._write(printer_id, status, error, interval)
        self.order.append(status)
        if self.held.is_set() and not slow:
            self.overtaken.set()


async def _until(condition):
    async with asyncio.timeout(WAIT_SECONDS):
        while not condition():
            await asyncio.sleep(0.001)


def _bambu(make_printer):
    return make_printer(
        provider=PrinterProvider.BAMBU_LAN,
        bambu_host="127.0.0.1",
        bambu_serial="01P00A000000001",
        bambu_access_code="31415926",
    )


@pytest.fixture
def wires(hub, monkeypatch):
    from printstash_core.printers.bambu import BambuClient

    factory, wires = make_mqtt_factory(
        PrintSim(total_mm=1, total_seconds=1, print_seconds=1),
        pushall_report={"print": {"gcode_state": "IDLE", "msg": 0}},
    )
    monkeypatch.setattr(BambuClient, "_default_mqtt_client", staticmethod(factory))
    hub._provider_builder = partial(
        get_provider_client, registry=build_provider_registry()
    )
    return wires


@pytest.mark.usefixtures("threaded_hub_db")
class TestReportOrder:
    @pytest.mark.asyncio
    async def test_a_newer_report_is_not_overwritten_by_an_older_one(
        self, hub, make_printer, wires, monkeypatch
    ):
        printer = _bambu(make_printer)
        write = SlowWrite(hub, PrinterStatus.PRINTING)
        monkeypatch.setattr(hub, "_mark_status_db", write)
        await hub.add_printer(printer.id)
        try:
            await _until(lambda: PrinterStatus.READY in write.order and len(wires) == 2)

            for state in ("RUNNING", "PAUSE"):
                wires[-1]._deliver({"print": {"gcode_state": state}})
            await _until(lambda: len(write.order) >= 3)
        finally:
            await hub.stop_all()

        assert write.order[-2:] == [PrinterStatus.PRINTING, PrinterStatus.PAUSED]

    @pytest.mark.asyncio
    async def test_a_closed_connection_leaves_nothing_writing(
        self, hub, make_printer, wires, monkeypatch, db_session
    ):
        printer = _bambu(make_printer)
        write = SlowWrite(hub, PrinterStatus.PRINTING)
        monkeypatch.setattr(hub, "_mark_status_db", write)
        await hub.add_printer(printer.id)
        try:
            await _until(lambda: PrinterStatus.READY in write.order and len(wires) == 2)
            wires[-1]._deliver({"print": {"gcode_state": "RUNNING"}})
            await _until(write.held.is_set)

            await hub.restart_printer(printer.id)
            hub._last_status_write.pop(printer.id, None)
            await _until(lambda: len(write.order) >= 3)
        finally:
            await hub.stop_all()

        assert write.order[-1] is PrinterStatus.READY
        with hub._session_factory.session() as session:
            assert session.get(Printer, printer.id).status is PrinterStatus.READY
