"""The hub keeps the last messages of every printer it listens to."""

import pytest
from printstash_core.printers import ProviderError

from app.db.models import PrinterProvider
from app.modules.printing.message_log import MessageKind
from tests.integration.modules.printing._hub_sessions import run_session


class _Printer:
    """Answers once, reports twice and hangs up."""

    def __init__(self, stop, failure=None):
        self._stop = stop
        self._failure = failure

    async def query_status(self):
        if self._failure is not None:
            self._stop.set()
            raise self._failure
        return {"result": {"status": {}}}

    async def subscribe_status(self, on_status, *, stop_event=None):
        await on_status({"print_stats": {"state": "standby", "filename": "a.gcode"}})
        await on_status({"fan": {"speed": 0.5}})
        self._stop.set()


class _TalkingPrinter(_Printer):
    def observe_messages(self, observer):
        self._observer = observer

    async def subscribe_status(self, on_status, *, stop_event=None):
        self._observer({"print": {"gcode_state": "IDLE", "sn": "01P00A000000001"}})
        await super().subscribe_status(on_status, stop_event=stop_event)


@pytest.fixture
def stop():
    import asyncio

    return asyncio.Event()


@pytest.fixture
def listen(hub, make_printer, stop):
    async def run(client):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        hub._provider_builder = lambda _: client
        await run_session(hub, printer.id, stop=stop)
        return printer.id

    return run


class TestMessages:
    @pytest.mark.asyncio
    async def test_keeps_what_was_read_from_each_report(self, hub, listen, stop):
        printer_id = await listen(_Printer(stop))

        assert [
            (entry.kind, entry.content, entry.withheld)
            for entry in hub.messages(printer_id)
        ] == [
            (MessageKind.STATUS, {"print_stats": {"state": "standby"}}, 1),
            (MessageKind.STATUS, {"fan": {"speed": 0.5}}, 0),
        ]

    @pytest.mark.asyncio
    async def test_keeps_the_raw_message_where_the_printer_shows_it(
        self, hub, listen, stop
    ):
        printer_id = await listen(_TalkingPrinter(stop))

        assert [(e.kind, e.content, e.withheld) for e in hub.messages(printer_id)] == [
            (MessageKind.MESSAGE, {"print": {"gcode_state": "IDLE"}}, 1)
        ]

    @pytest.mark.asyncio
    async def test_keeps_why_a_connection_failed(self, hub, listen, stop):
        failure = ProviderError("192.0.2.10", code="provider_authentication_failed")

        printer_id = await listen(_Printer(stop, failure))

        assert [entry.problem for entry in hub.messages(printer_id)] == [
            "provider_authentication_failed"
        ]

    @pytest.mark.asyncio
    async def test_forgets_a_printer_that_was_removed(self, hub, listen, stop):
        printer_id = await listen(_Printer(stop))

        await hub.remove_printer(printer_id)

        assert hub.messages(printer_id) is None
