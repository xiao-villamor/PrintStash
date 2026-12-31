"""One print on a Klipper printer stays one job with its own ending.

Klipper, Moonraker or the whole host can stop in the middle of a print, or right
after its last line, and the printer's clock can jump. Each case drives the real
hub and the real history sync against the emulated printer over its sockets.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Iterator
from datetime import timedelta
from decimal import Decimal

import pytest
from printstash_core_testkit.mock_printer import MockState
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    FailureCategory,
    OperatorGateState,
    PrintFailure,
    PrintJob,
    PrintJobState,
)
from app.db.models.attempt_receipts import AttemptSettlement
from app.db.models.production_attempts import ProductionAttempt
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.printing import history_sync
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.expenses.reporting import read as cost_report
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.printing.printer_reports import epoch_instant
from app.modules.printing.production_costing import launch_job_cost
from app.schemas.cost_reports import CostReportQuery
from tests.factories import (
    a_gcode_artifact,
    build_metadata,
    build_print_job,
    build_printer,
    build_printer_profile,
    build_user,
)
from tests.fakes.mock_printer import create_app
from tests.fakes.printer_hub import build_hub
from tests.fakes.server import start_server

FILE = "bracket.gcode"
LENGTH_S = 600.0
LAYERS = "G1 X10 Y10 E1.5 F1800\nG1 X20 Y10 E1.5\n" * 60
SLICER_SETTINGS = "; slicer_setting = 0.2\n" * 12
_EXPENSES = {
    "acquisition_cost": 500,
    "lifetime_hours": 1000,
    "lifetime_maintenance": 100,
    "power_watts": 200,
    "electricity_per_kwh": 0.25,
    "extra_per_hour": 1,
    "failure_rate_percent": 20,
}


@pytest.fixture(autouse=True)
def _threaded(threaded_hub_db: None) -> None:
    pass


def _live_progress(hub: PrinterHub, printer_id: int) -> float:
    storage = (hub.snapshots.get(printer_id) or {}).get("virtual_sdcard") or {}
    return storage.get("progress") or 0.0


class Bench:
    """An emulated printer, the hub that follows it, and what gets recorded."""

    def __init__(self, session: Session, url: str, state: MockState) -> None:
        self.session = session
        self.state = state
        self.printer = build_printer(session, moonraker_url=url)
        self.printer_id = stored_id(self.printer)
        self.registry = build_provider_registry()

    def _client(self, printer):
        return get_provider_client(printer, registry=self.registry)

    @contextlib.asynccontextmanager
    async def watched(self) -> AsyncGenerator[PrinterHub]:
        hub = build_hub(provider_builder=self._client)
        await hub.add_printer(self.printer_id)
        try:
            yield hub
        finally:
            await hub.remove_printer(self.printer_id)

    async def read_history(self) -> None:
        def read() -> history_sync.SyncReport:
            history_sync.request_for(get_session_factory(), self.printer_id)
            return history_sync.sync_printer(self.printer_id, self._client)

        report = await asyncio.to_thread(read)
        assert report.error is None

    def jobs(self) -> list[PrintJob]:
        with get_session_factory().scoped_session() as session:
            jobs = session.exec(select(PrintJob).order_by(col(PrintJob.id))).all()
            session.expunge_all()
            return list(jobs)

    def states(self) -> list[PrintJobState]:
        return [PrintJobState(job.state) for job in self.jobs()]

    async def reach(self, *expected: PrintJobState) -> None:
        try:
            async with asyncio.timeout(12):
                while self.states() != list(expected):
                    await asyncio.sleep(0.05)
        except TimeoutError:
            raise AssertionError(f"{self.states()} never became {expected}") from None

    async def named(self, run_id: str) -> None:
        async with asyncio.timeout(12):
            while self.jobs()[-1].provider_job_id != run_id:
                await asyncio.sleep(0.05)

    async def print_up_to(self, hub: PrinterHub, share: float) -> None:
        """Print this much of the file and wait until the live connection says so."""
        self.state.sim.seek(share)
        async with asyncio.timeout(8):
            while _live_progress(hub, self.printer_id) < share:
                await asyncio.sleep(0.05)

    def attempts(self) -> list[tuple[str | None, PrintJobState]]:
        with get_session_factory().scoped_session() as session:
            rows = session.exec(
                select(ProductionAttempt).order_by(col(ProductionAttempt.ordinal))
            )
            return [(row.provider_job_id, row.state) for row in rows]

    def send_priced(self) -> None:
        """A print PrintStash sent to a printer whose costs are known."""
        profile = build_printer_profile(self.session, expenses=_EXPENSES)
        self.printer.cost_profile_id = profile.id
        artifact = a_gcode_artifact(self.session, "Bracket", filename=FILE)
        build_metadata(
            self.session,
            artifact,
            material_type="PLA",
            filament_weight_g=100,
            filament_cost=2,
        )
        job = build_print_job(
            self.session,
            artifact,
            printer=self.printer,
            state=PrintJobState.STARTED,
            source="vault",
            remote_filename=FILE,
        )
        launch_job_cost(self.session, self.printer, job, artifact)
        self.session.commit()

    def reported_materials(self) -> list[Decimal]:
        """What the cost report charges for the filament of each attempt."""
        now = ensure_utc(utcnow())
        with get_session_factory().scoped_session() as session:
            for work in session.exec(select(AttemptSettlement)).all():
                work.due_at = now - timedelta(seconds=1)
                settlement_jobs.settle(session, work.attempt_id)
            session.commit()
            report = cost_report.read(
                session,
                build_user(session, superuser=True),
                CostReportQuery(
                    currency="USD",
                    start=now - timedelta(days=1),
                    end=now + timedelta(days=1),
                ),
            )
            return [
                entry.technical_amount
                for entry in report.entries
                if entry.category == "material" and entry.technical_amount is not None
            ]

    def windows(self) -> list[timedelta | None]:
        with get_session_factory().scoped_session() as session:
            return [
                row.finished_at - row.started_at
                if row.finished_at is not None and row.started_at is not None
                else None
                for row in session.exec(
                    select(ProductionAttempt).order_by(col(ProductionAttempt.id))
                )
            ]


@pytest.fixture
def bench(db_session: Session) -> Iterator[Bench]:
    app, state = create_app(
        total_mm=1000.0, total_seconds=LENGTH_S, print_seconds=LENGTH_S
    )
    running = start_server(app)
    try:
        yield Bench(db_session, running.base_url, state)
    finally:
        running.stop()


def _share_until(content: str, line: str) -> float:
    """How much of the file is behind the printer once ``line`` is running."""
    return (content.index(line) + 1) / len(content)


async def _restart_klipper_at(bench: Bench, content: str, line: str) -> None:
    bench.state.store(FILE, content.encode())
    bench.state.sim.total_seconds = 100 * LENGTH_S
    bench.state.start(FILE)
    async with bench.watched() as hub:
        await bench.reach(PrintJobState.PRINTING)
        await bench.print_up_to(hub, _share_until(content, line))
        bench.state.stop_klipper()
        await asyncio.sleep(0.6)
        bench.state.start_klipper()
        async with asyncio.timeout(12):
            while bench.jobs()[0].finished_at is None:
                await asyncio.sleep(0.05)


class TestKlipperRestart:
    @pytest.mark.parametrize(
        ("ending", "running"),
        [
            pytest.param("M104 S0\nSAVE_CONFIG\n", "SAVE_CONFIG", id="save-config"),
            pytest.param("PRINT_END\nM73 P100\n", "PRINT_END", id="end-macro"),
            pytest.param("FIRMWARE_RESTART", "FIRMWARE_RESTART", id="no-newline"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_restart_by_the_end_gcode_completes_the_print(
        self, bench: Bench, ending: str, running: str
    ) -> None:
        settings = SLICER_SETTINGS if ending.endswith("\n") else ""

        await _restart_klipper_at(bench, LAYERS + ending + settings, running)
        await bench.read_history()

        [job] = bench.jobs()
        assert (job.state, job.progress, job.error) == (
            PrintJobState.COMPLETED,
            1.0,
            None,
        )

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(
                LAYERS + "M117 here\n" + LAYERS + "SAVE_CONFIG\n", id="in-the-middle"
            ),
            pytest.param(
                LAYERS + "M117 here\nG1 X30 Y10 E1.5\nSAVE_CONFIG\n" + SLICER_SETTINGS,
                id="one-line-before-the-end",
            ),
            pytest.param(LAYERS + "M117 here\nLAST_LAYER\n", id="a-macro-is-left"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_restart_with_lines_left_fails_the_print(
        self, bench: Bench, content: str
    ) -> None:
        await _restart_klipper_at(bench, content, "M117 here")
        await bench.read_history()

        assert bench.states() == [PrintJobState.FAILED]

    @pytest.mark.asyncio
    async def test_a_file_that_is_gone_proves_no_end(self, bench: Bench) -> None:
        bench.state.start(FILE)
        async with bench.watched() as hub:
            await bench.reach(PrintJobState.PRINTING)
            await bench.print_up_to(hub, 0.99)
            bench.state.stop_klipper()
            bench.state.start_klipper()
            await bench.reach(PrintJobState.FAILED)


class TestHistoryLeftOpen:
    """Before 0.9, Moonraker never closed the job of a print it lost."""

    @pytest.fixture(autouse=True)
    def _legacy(self, bench: Bench) -> None:
        bench.state.legacy_history = True

    async def _lose_a_start(self, bench: Bench) -> None:
        artifact = a_gcode_artifact(bench.session, "Bracket", filename=FILE)
        bench.state.start(FILE)
        open_job = bench.state.active_history_job()
        assert open_job is not None
        build_print_job(
            bench.session,
            artifact,
            printer=bench.printer,
            state=PrintJobState.STARTED,
            source="vault",
            remote_filename=FILE,
            provider_job_id="000001",
            provider_started_at=epoch_instant(open_job["start_time"]),
        )
        bench.session.commit()
        bench.state.cut_power()

    @pytest.mark.asyncio
    async def test_a_start_lost_to_a_power_cut_ends_as_one_job(
        self, bench: Bench
    ) -> None:
        await self._lose_a_start(bench)

        await bench.read_history()
        await bench.read_history()

        [job] = bench.jobs()
        assert (job.state, job.provider_job_id) == (PrintJobState.FAILED, "000001")
        with get_session_factory().scoped_session() as session:
            [failure] = session.exec(select(PrintFailure)).all()
            assert failure.category is FailureCategory.POWER_LOSS

    @pytest.mark.asyncio
    async def test_a_reprint_after_a_lost_start_is_another_job(
        self, bench: Bench
    ) -> None:
        bench.state.clock_error = 6 * 3600.0
        await self._lose_a_start(bench)
        await bench.read_history()
        bench.state.start(FILE)

        async with bench.watched():
            await bench.reach(PrintJobState.FAILED, PrintJobState.PRINTING)

    @pytest.mark.asyncio
    async def test_a_later_print_closes_the_one_before_it(self, bench: Bench) -> None:
        bench.state.start("lost.gcode")
        bench.state.cut_power()
        bench.state.start(FILE)
        bench.state.advance(LENGTH_S)

        await bench.read_history()

        assert [(job.remote_filename, job.state) for job in bench.jobs()] == [
            ("lost.gcode", PrintJobState.FAILED),
            (FILE, PrintJobState.COMPLETED),
        ]

    @pytest.mark.parametrize("ended", [False, True], ids=["printing", "complete"])
    @pytest.mark.asyncio
    async def test_a_print_klipper_still_shows_is_not_closed(
        self, bench: Bench, ended: bool
    ) -> None:
        bench.state.start(FILE)
        bench.state.restart_moonraker(crashed=True)
        if ended:
            bench.state.advance(LENGTH_S)

        await bench.read_history()

        assert bench.jobs() == []


class TestPrinterClock:
    THREE_DAYS = 3 * 86400.0

    @pytest.mark.parametrize("watched", [True, False], ids=["watched", "unseen"])
    @pytest.mark.parametrize(
        "error", [-THREE_DAYS, 6 * 3600.0], ids=["was-behind", "was-ahead"]
    )
    @pytest.mark.asyncio
    async def test_a_clock_corrected_during_a_print_keeps_its_length(
        self, bench: Bench, error: float, watched: bool
    ) -> None:
        with get_session_factory().scoped_session() as session:
            printer = session.get_one(type(bench.printer), bench.printer_id)
            printer.created_at -= timedelta(days=30)
            session.add(printer)
            session.commit()
        bench.state.clock_error = error
        bench.state.start(FILE)
        bench.state.advance(LENGTH_S - 5)
        if watched:
            async with bench.watched():
                await bench.reach(PrintJobState.PRINTING)
                await bench.named("000001")
                bench.state.clock_error = 0.0
                bench.state.advance(LENGTH_S)
                await bench.reach(PrintJobState.COMPLETED)
        else:
            bench.state.clock_error = 0.0
            bench.state.advance(LENGTH_S)

        await bench.read_history()
        await bench.read_history()

        assert bench.states() == [PrintJobState.COMPLETED]
        [window] = bench.windows()
        assert window is not None
        assert abs(window.total_seconds() - LENGTH_S) < 15

    @pytest.mark.asyncio
    async def test_a_clock_set_back_does_not_end_the_running_print(
        self, bench: Bench
    ) -> None:
        """The print before it began later by the printer's clock."""
        bench.state.start("before.gcode")
        bench.state.advance(LENGTH_S)
        bench.state.status()
        bench.state.clock_error = -3600.0
        with get_session_factory().scoped_session() as session:
            printer = session.get_one(type(bench.printer), bench.printer_id)
            printer.created_at -= timedelta(days=30)
            session.add(printer)
            session.commit()
        bench.state.start(FILE)
        bench.state.advance(60)
        bench.state.restart_moonraker(crashed=True)

        await bench.read_history()

        assert [job.remote_filename for job in bench.jobs()] == ["before.gcode"]


class TestPowerLossRecovery:
    async def _lose_power(self, bench: Bench) -> None:
        bench.state.start(FILE)
        bench.state.advance(LENGTH_S / 2)
        await bench.reach(PrintJobState.PRINTING)
        await bench.named("000001")
        bench.state.cut_power()
        await bench.reach(PrintJobState.FAILED)

    @pytest.mark.parametrize(
        ("legacy", "history_first"),
        [
            pytest.param(True, True, id="0.8-after-the-history"),
            pytest.param(False, False, id="0.9-before-the-history"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_print_with_its_time_restored_stays_one_job(
        self, bench: Bench, history_first: bool, legacy: bool
    ) -> None:
        bench.state.legacy_history = legacy
        async with bench.watched():
            await self._lose_power(bench)
            if history_first:
                await bench.read_history()
            bench.state.recover(FILE, LENGTH_S / 2)
            await bench.reach(PrintJobState.PRINTING)
            await bench.named("000002")
            await bench.read_history()
            await bench.reach(PrintJobState.PRINTING)
            bench.state.advance(LENGTH_S)
            await bench.reach(PrintJobState.COMPLETED)
        await bench.read_history()

        [job] = bench.jobs()
        assert (job.state, job.error, job.provider_job_id) == (
            PrintJobState.COMPLETED,
            None,
            "000002",
        )
        assert bench.attempts() == [
            ("000001", PrintJobState.FAILED),
            ("000002", PrintJobState.COMPLETED),
        ]
        with get_session_factory().scoped_session() as session:
            assert session.exec(select(PrintFailure)).all() == []

    @pytest.mark.asyncio
    async def test_the_cost_report_counts_a_resumed_print_once(
        self, bench: Bench
    ) -> None:
        bench.send_priced()
        async with bench.watched():
            await self._lose_power(bench)
            bench.state.recover(FILE, LENGTH_S / 2)
            await bench.reach(PrintJobState.PRINTING)
            await bench.named("000002")
            bench.state.advance(LENGTH_S)
            await bench.reach(PrintJobState.COMPLETED)
        await bench.read_history()
        await bench.read_history()

        [job] = bench.jobs()
        materials = bench.reported_materials()
        assert job.filament_used_mm == pytest.approx(1000, abs=5)
        assert job.production_cost is not None
        assert len(materials) == 2
        assert float(sum(materials)) == pytest.approx(
            job.production_cost["material"], abs=0.0002
        )

    @pytest.mark.asyncio
    async def test_a_second_power_cut_is_a_third_attempt(self, bench: Bench) -> None:
        async with bench.watched():
            await self._lose_power(bench)
            for share, run_id in ((0.5, "000002"), (0.7, "000003")):
                bench.state.recover(FILE, LENGTH_S * share)
                await bench.reach(PrintJobState.PRINTING)
                await bench.named(run_id)
                bench.state.cut_power()
                await bench.reach(PrintJobState.FAILED)

        assert bench.attempts() == [
            ("000001", PrintJobState.FAILED),
            ("000002", PrintJobState.FAILED),
            ("000003", PrintJobState.FAILED),
        ]

    @pytest.mark.parametrize(
        ("filename", "elapsed"),
        [
            pytest.param(FILE, 0.0, id="started-over"),
            pytest.param("plr.gcode", 0.0, id="generated-file"),
            pytest.param("other.gcode", LENGTH_S / 2, id="another-file"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_print_that_proves_no_continuation_is_another_job(
        self, bench: Bench, filename: str, elapsed: float
    ) -> None:
        async with bench.watched():
            await self._lose_power(bench)
            bench.state.recover(filename, elapsed)
            await bench.reach(PrintJobState.FAILED, PrintJobState.PRINTING)

    @pytest.mark.asyncio
    async def test_a_print_after_another_one_is_another_job(self, bench: Bench) -> None:
        async with bench.watched():
            await self._lose_power(bench)
            bench.state.start("between.gcode")
            await bench.reach(PrintJobState.FAILED, PrintJobState.PRINTING)
            bench.state.advance(LENGTH_S)
            await bench.reach(PrintJobState.FAILED, PrintJobState.COMPLETED)
            bench.state.recover(FILE, LENGTH_S / 2)
            await bench.reach(
                PrintJobState.FAILED, PrintJobState.COMPLETED, PrintJobState.PRINTING
            )

    @pytest.mark.asyncio
    async def test_the_bed_is_held_again_when_the_print_ends(
        self, bench: Bench
    ) -> None:
        with get_session_factory().scoped_session() as session:
            printer = session.get_one(type(bench.printer), bench.printer_id)
            printer.operator_release_required = True
            session.add(printer)
            session.commit()
        artifact = a_gcode_artifact(bench.session, "Bracket", filename=FILE)
        build_print_job(
            bench.session,
            artifact,
            printer=bench.printer,
            state=PrintJobState.STARTED,
            source="vault",
            remote_filename=FILE,
        )
        bench.session.commit()
        gates: list[OperatorGateState] = []
        async with bench.watched():
            await self._lose_power(bench)
            gates.append(bench.jobs()[0].operator_gate_state)
            bench.state.recover(FILE, LENGTH_S / 2)
            await bench.reach(PrintJobState.PRINTING)
            gates.append(bench.jobs()[0].operator_gate_state)
            bench.state.advance(LENGTH_S)
            await bench.reach(PrintJobState.COMPLETED)
            gates.append(bench.jobs()[0].operator_gate_state)

        assert gates == [
            OperatorGateState.PENDING,
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        ]
