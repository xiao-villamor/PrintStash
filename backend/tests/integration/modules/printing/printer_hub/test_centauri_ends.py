"""How a Centauri print ended is what its job records.

The firmware reports a failed and a cancelled print with the same step, and
returns to idle within a second. A failure taken for a cancellation raises no
alert, and nobody looks at the printer. A Carbon at rest keeps the code of the
last print and resets its elapsed time.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from sqlmodel import Session, select

from app.db.models import PrinterProvider, PrintJob, PrintJobState
from app.modules.printing.elegoo_centauri import ElegooCentauriClient
from app.modules.printing.printer_hub import PrinterHub
from tests.factories import build_printer
from tests.fakes.mock_centauri import (
    CC2_CANCELS,
    CC2_COMPLETES,
    CC2_FAILS,
    CC2_FAILS_STEP_FIRST,
    CC2_STOPS_UNEXPLAINED,
    FakeCentauriConnection,
    SimulatedCC2Broker,
)
from tests.fakes.print_sim import PrintSim


class TestCarbon2PrintEnds:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("ending", "state"),
        [
            pytest.param(CC2_COMPLETES, PrintJobState.COMPLETED, id="completed"),
            pytest.param(CC2_FAILS, PrintJobState.FAILED, id="failed"),
            pytest.param(
                CC2_FAILS_STEP_FIRST, PrintJobState.FAILED, id="failed-step-first"
            ),
            pytest.param(CC2_CANCELS, PrintJobState.CANCELLED, id="cancelled"),
            pytest.param(
                CC2_STOPS_UNEXPLAINED, PrintJobState.CANCELLED, id="stopped-unexplained"
            ),
        ],
    )
    async def test_records_how_the_print_ended(
        self,
        hub: PrinterHub,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        ending: Sequence[dict[str, Any]],
        state: PrintJobState,
    ) -> None:
        sim = PrintSim(total_mm=1000, total_seconds=600, print_seconds=600)
        sim.start("cube.gcode")
        broker = SimulatedCC2Broker(sim)
        broker.install(monkeypatch)
        printer = build_printer(db_session, provider=PrinterProvider.ELEGOO_CENTAURI)
        assert printer.id is not None
        printer_id = printer.id
        hub._status_connections[printer_id] = connection = object()
        stop = asyncio.Event()
        shown: list[str] = []

        async def deliver(status: dict[str, Any]) -> None:
            await hub._handle_status(
                printer_id,
                status,
                provider=PrinterProvider.ELEGOO_CENTAURI,
                connection=connection,
            )
            if not shown:
                broker.push(*ending)
            shown.append(status["print_stats"]["state"])
            if len(shown) == 1 + len(ending):
                stop.set()

        async with asyncio.timeout(10):
            await ElegooCentauriClient(
                "192.0.2.10", model="elegoo_centauri_carbon_2", access_code="mock"
            ).subscribe_status(deliver, stop_event=stop)

        assert (shown[0], shown[-1]) == ("printing", "standby")
        (job,) = db_session.exec(select(PrintJob)).all()
        assert (job.remote_filename, job.state) == ("cube.gcode", state)


class TestCarbonPrintEnds:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("end", "state"),
        [
            pytest.param(PrintSim.progress, PrintJobState.COMPLETED, id="completed"),
            pytest.param(PrintSim.cancel, PrintJobState.CANCELLED, id="cancelled"),
            pytest.param(PrintSim.fail, PrintJobState.FAILED, id="failed"),
        ],
    )
    async def test_an_elapsed_time_reset_at_the_end_is_not_recorded(
        self,
        hub: PrinterHub,
        db_session: Session,
        end: Callable[[PrintSim], object],
        state: PrintJobState,
    ) -> None:
        clock = [0.0]
        sim = PrintSim(
            total_mm=1000,
            total_seconds=600,
            print_seconds=600,
            monotonic=lambda: clock[0],
        )
        sim.start("cube.gcode")
        printer = build_printer(db_session, provider=PrinterProvider.ELEGOO_CENTAURI)
        assert printer.id is not None

        for seconds in (590, 600):
            clock[0] = seconds
            if seconds == 600:
                end(sim)
            await hub._handle_status(
                printer.id,
                ElegooCentauriClient.normalize_status(
                    await FakeCentauriConnection(sim).status()
                ),
                provider=PrinterProvider.ELEGOO_CENTAURI,
            )

        (job,) = db_session.exec(select(PrintJob)).all()
        assert (job.state, job.actual_duration_s) == (state, None)
