"""A worker must be fully wired before it starts and keep every write in its own database."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy import event
from sqlmodel import create_engine

from app.db.models import Printer, PrinterHistorySync, PrinterStatus
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
)
from app.modules.printing.printer_hub import PrinterHub
from app.runtime.realtime import InProcessBus
from tests._vault_database import create_vault_database
from tests.factories import build_printer
from tests.fakes.printer_hub import ready_printer


@pytest.fixture
def separate_factory(tmp_path):
    path = tmp_path / "second.sqlite"
    create_vault_database(path)
    engine = create_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", _set_sqlite_pragmas)
    try:
        yield SQLiteSessionFactory(engine)
    finally:
        engine.dispose()


@pytest.fixture
def buses():
    return InProcessBus(), InProcessBus()


@pytest.fixture
def hubs(separate_factory, make_printer, request, buses):
    release = getattr(request, "param", False)
    printer = make_printer(
        status=PrinterStatus.UNKNOWN, operator_release_required=release
    )
    with separate_factory.session() as session:
        build_printer(
            session,
            id=printer.id,
            status=PrinterStatus.UNKNOWN,
            operator_release_required=release,
        )
    first = PrinterHub(
        buses[0], session_factory=separate_factory, provider_builder=ready_printer
    )
    second = PrinterHub(
        buses[1],
        session_factory=get_session_factory(),
        provider_builder=ready_printer,
    )
    return first, second, printer.id


async def _report(hub, printer_id):
    try:
        await hub.add_printer(printer_id)
        await asyncio.wait_for(hub.tasks[printer_id], 5)
    finally:
        await hub.stop_all()


def _history(factory, printer_id):
    with factory.session() as session:
        return session.get(PrinterHistorySync, printer_id) is not None


@pytest.fixture(params=["missing", "null"])
def incomplete_wiring(request, dependency):
    wiring: dict[str, Any] = dict(
        bus=InProcessBus(),
        session_factory=get_session_factory(),
        provider_builder=ready_printer,
    )
    if request.param == "missing":
        del wiring[dependency]
    else:
        wiring[dependency] = None
    return wiring


class TestPrinterHub:
    @pytest.mark.asyncio
    async def test_updates_only_its_own_printer(self, hubs, separate_factory):
        first, _, printer_id = hubs

        await _report(first, printer_id)

        with (
            separate_factory.session() as own,
            get_session_factory().session() as other,
        ):
            assert own.get_one(Printer, printer_id).status == PrinterStatus.READY
            assert other.get_one(Printer, printer_id).status == PrinterStatus.UNKNOWN

    @pytest.mark.asyncio
    async def test_delivers_only_to_its_own_subscribers(self, hubs, buses):
        first, second, printer_id = hubs
        received = []

        async def first_sink(message):
            received.append(("first", message["type"]))

        async def second_sink(message):
            received.append(("second", message["type"]))

        await buses[0].subscribe(f"printer:{printer_id}", first_sink)
        await buses[1].subscribe(f"printer:{printer_id}", second_sink)

        await _report(first, printer_id)
        assert received == [("first", "update")]
        await _report(second, printer_id)

        assert received == [("first", "update"), ("second", "update")]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("hubs", [True], indirect=True, ids=["operator-release"])
    async def test_marks_only_its_own_queue_before_reporting_ready(
        self, hubs, separate_factory
    ):
        first, _, printer_id = hubs
        waits = []

        async def on_ready(message):
            waits.append(
                (
                    _history(separate_factory, printer_id),
                    _history(get_session_factory(), printer_id),
                )
            )

        await first.attach(printer_id, on_ready)
        await _report(first, printer_id)

        assert waits == [(True, False)]

    @pytest.mark.asyncio
    async def test_requests_history_only_in_its_own_database(
        self, hubs, separate_factory
    ):
        first, _, printer_id = hubs

        await _report(first, printer_id)

        assert _history(separate_factory, printer_id)
        assert not _history(get_session_factory(), printer_id)

    @pytest.mark.parametrize(
        "dependency", ["bus", "session_factory", "provider_builder"]
    )
    def test_rejects_incomplete_construction(self, dependency, incomplete_wiring):
        with pytest.raises(TypeError, match=dependency):
            PrinterHub(**incomplete_wiring)
