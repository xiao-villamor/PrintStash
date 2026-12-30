"""A Centauri that serves one client is still paused, resumed, cancelled and read.

These printers refuse clients beyond a handful, and the owner's app and slicer take
some. PrintStash used to open a second connection for every command, so a pause was
refused exactly when the printer was busy. Each printer here has room for the
monitor alone.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from pycentauri import cc2 as cc2_transport
from pycentauri import client as carbon_transport
from sqlmodel import Session, select

from app.db.models import Printer, PrinterProvider, PrinterRole, PrintJob
from app.main import app
from app.modules.printing import history_sync
from tests.e2e._native_monitors import observed_job
from tests.factories import bearer, build_printer, build_user, grant_printer_role
from tests.fakes.mock_centauri import (
    CC1_HISTORY,
    CC2_HISTORY,
    ClientCount,
    RunningCentauriServer,
    SimulatedCC2Broker,
    StartFault,
    start_cc1_server,
)
from tests.fakes.print_sim import PrintSim

CARBON = "elegoo_centauri_carbon"
CARBON_2 = "elegoo_centauri_carbon_2"
BOTH = pytest.mark.parametrize("model", [CARBON, CARBON_2])


@dataclass
class Centauri:
    api: httpx.AsyncClient
    headers: dict[str, str]
    printer_id: int
    printer: RunningCentauriServer | SimulatedCC2Broker

    @property
    def clients(self) -> ClientCount:
        return self.printer.clients

    async def press(self, action: str) -> httpx.Response:
        return await self.api.post(
            f"/api/v1/printers/{self.printer_id}/{action}", headers=self.headers
        )

    async def shows(self, state: str) -> None:
        await observed_job(self.api, self.headers, self.printer_id, state)


Connect = Callable[..., Awaitable[Centauri]]


@pytest_asyncio.fixture
async def connect(
    api: httpx.AsyncClient,
    superuser_headers: dict[str, str],
    e2e_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Connect]:
    """Watch a printer with the real hub until its second connection, the live one.

    The hub closes a first connection of its own before it follows the printer.
    """
    monkeypatch.setattr("printstash_core.printers.elegoo_centauri._LIVE_PERIOD_MS", 200)
    async with AsyncExitStack() as stack:

        async def begin(
            model: str,
            *control_faults: StartFault,
            printing: bool = True,
        ) -> Centauri:
            sim = PrintSim(total_mm=1000, total_seconds=600, print_seconds=600)
            if printing:
                sim.start("cube.gcode")
            printer: RunningCentauriServer | SimulatedCC2Broker
            if model == CARBON:
                printer = start_cc1_server(
                    sim,
                    max_clients=1,
                    control_faults=control_faults,
                    history=CC1_HISTORY,
                )
                stack.callback(printer.stop)
                monkeypatch.setattr(carbon_transport, "WS_PORT", printer.port)
            else:
                printer = SimulatedCC2Broker(
                    sim,
                    max_clients=1,
                    control_faults=control_faults,
                    history=CC2_HISTORY,
                )
                printer.install(monkeypatch)
            row = build_printer(
                e2e_db,
                provider=PrinterProvider.ELEGOO_CENTAURI,
                provider_variant=model,
                elegoo_centauri_host="127.0.0.1",
                elegoo_centauri_access_code="mock",
                created_at=datetime(2023, 1, 1, tzinfo=UTC),
            )
            assert row.id is not None
            hub = app.state.printer_hub
            stack.push_async_callback(hub.stop_all)
            await hub.add_printer(row.id)
            bench = Centauri(api, superuser_headers, row.id, printer)
            async with asyncio.timeout(10):
                while bench.clients.ever < 2 or not bench.clients.now:
                    await asyncio.sleep(0.02)
                frame = hub._status_frame
                while hub._status_frame == frame:
                    await asyncio.sleep(0.02)
            return bench

        yield begin


class TestOneClient:
    @pytest.mark.asyncio
    @BOTH
    async def test_the_print_is_controlled(self, connect: Connect, model: str) -> None:
        centauri = await connect(model)
        shown = {"pause": "paused", "resume": "printing", "cancel": "cancelled"}

        for action, state in shown.items():
            answer = await centauri.press(action)
            assert answer.status_code == 200, answer.text
            await centauri.shows(state)

        assert centauri.printer.controls == list(shown)
        assert centauri.clients.most == 1

    @pytest.mark.asyncio
    @BOTH
    async def test_a_lost_reply_is_reported_without_a_second_command(
        self, connect: Connect, model: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cc2_transport, "CONTROL_TIMEOUT_S", 0.5)
        centauri = await connect(model, StartFault.CLOSE)

        answer = await centauri.press("pause")

        assert answer.status_code == 502, answer.text
        assert answer.json()["detail"] == "printer_command_unconfirmed"
        assert centauri.printer.controls == ["pause"]

    @pytest.mark.asyncio
    async def test_a_cancel_the_carbon_does_not_accept_leaves_the_print_running(
        self, connect: Connect
    ) -> None:
        centauri = await connect(CARBON, StartFault.REFUSE)
        await centauri.shows("printing")

        answer = await centauri.press("cancel")

        assert answer.status_code == 502, answer.text
        assert answer.json()["detail"] == "printer_command_unconfirmed"
        await centauri.shows("printing")

    @pytest.mark.asyncio
    @BOTH
    async def test_a_person_who_may_only_look_sends_nothing(
        self, connect: Connect, model: str, e2e_db: Session
    ) -> None:
        centauri = await connect(model)
        printer = e2e_db.get_one(Printer, centauri.printer_id)
        viewer = build_user(e2e_db)
        grant_printer_role(e2e_db, viewer, printer, PrinterRole.VIEW)
        centauri.headers = bearer(viewer)

        answers = [
            await centauri.press(action) for action in ("pause", "resume", "cancel")
        ]

        assert [answer.status_code for answer in answers] == [403, 403, 403]
        assert centauri.printer.controls == []

    @pytest.mark.asyncio
    @BOTH
    async def test_a_job_reads_the_history(
        self, connect: Connect, model: str, e2e_db: Session
    ) -> None:
        centauri = await connect(model, printing=False)

        report = await asyncio.to_thread(
            history_sync.sync_printer,
            centauri.printer_id,
            app.state.printer_provider_registry,
        )

        assert (report.read, report.error) == (1, None)
        assert e2e_db.exec(select(PrintJob.remote_filename)).all() == ["earlier.gcode"]
        assert centauri.clients.most == 1

    @pytest.mark.asyncio
    @BOTH
    async def test_the_connection_checks_pass(
        self, connect: Connect, model: str
    ) -> None:
        centauri = await connect(model)

        answer = await centauri.api.get(
            f"/api/v1/printers/{centauri.printer_id}/diagnostics",
            headers=centauri.headers,
        )

        assert answer.json()["ok"], answer.text
        assert centauri.clients.most == 1

    @pytest.mark.asyncio
    @BOTH
    async def test_a_removed_printer_loses_its_connection(
        self, connect: Connect, model: str
    ) -> None:
        centauri = await connect(model)

        answer = await centauri.api.delete(
            f"/api/v1/printers/{centauri.printer_id}", headers=centauri.headers
        )

        assert answer.status_code == 204, answer.text
        async with asyncio.timeout(5):
            while centauri.clients.now:
                await asyncio.sleep(0.02)
        assert (await centauri.press("pause")).status_code == 404
        assert centauri.printer.controls == []
