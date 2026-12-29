"""End-to-end pipeline test against the mock Moonraker + Spoolman service.

Boots the mock on a real socket, runs the real ``PrinterHub`` WS subscription
against it, and asserts the full chain: simulated print -> job COMPLETED ->
filament grams measured -> Spoolman spool decremented. No provider mocking.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from printstash_core_testkit.print_sim import PrintSim
from printstash_core_testkit.printer_faults import ReportFault
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, col, select

from app.db.models import (
    FailureCategory,
    FileType,
    Printer,
    PrinterStatus,
    PrintFailure,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.models.production_attempts import ProductionAttempt
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.administration import runtime_config
from app.modules.printing import (
    dispatch_leases,
    fleet,
    history_sync,
    print_spools,
    spool_reservations,
    spoolman_editing,
)
from app.modules.printing.moonraker import MoonrakerClient, MoonrakerError
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import (
    ProviderError,
    build_provider_registry,
    get_provider_client,
)
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_user,
)
from tests.factories.stock_reservations import build_plain_demand
from tests.fakes.mock_printer import create_app
from tests.fakes.server import start_server


@pytest.fixture(autouse=True)
def _use_threaded_db(threaded_hub_db: None) -> None:
    """Runs the real PrinterHub against a genuinely concurrent-safe test DB.

    See ``threaded_hub_db`` in tests/conftest.py — this file drives real
    asyncio.to_thread DB writes racing the test's own main-thread reads.
    """


REMOTE = "demo.gcode"
HEATER_FAULT = "Heater extruder not heating at expected rate\nSee the documentation."
ESTIMATE_G = 6.8


class TestMoonrakerEmulator:
    def test_the_emulator_requires_the_api_key_on_every_transport(self) -> None:
        app, _state = create_app(api_key="secret")
        running = start_server(app)
        try:

            async def _run() -> None:
                assert (await MoonrakerClient(running.base_url, "secret").info())[
                    "result"
                ]
                with pytest.raises(MoonrakerError, match="moonraker 401"):
                    await MoonrakerClient(running.base_url, "wrong").info()

                statuses: list[dict] = []
                stop = asyncio.Event()

                async def on_status(status: dict) -> None:
                    statuses.append(status)
                    stop.set()

                await MoonrakerClient(running.base_url, "secret").subscribe(
                    on_status, stop_event=stop
                )
                assert statuses

            asyncio.run(_run())
        finally:
            running.stop()

    def test_resetting_the_file_clears_a_finished_print(self) -> None:
        app, state = create_app(total_mm=100.0, total_seconds=1.0, print_seconds=0.05)
        running = start_server(app)
        try:
            httpx.post(
                f"{running.base_url}/printer/print/start", params={"filename": REMOTE}
            )
            time.sleep(0.1)

            reset = httpx.post(
                f"{running.base_url}/printer/gcode/script",
                params={"script": "SDCARD_RESET_FILE"},
            )

            assert reset.status_code == 200
            assert (state.sim.state, state.sim.filename) == ("standby", "")
            assert [run["filename"] for run in state.history] == [REMOTE]
        finally:
            running.stop()

    def test_resetting_the_file_is_refused_while_printing(self) -> None:
        app, state = create_app(total_mm=100.0, total_seconds=600.0, print_seconds=60.0)
        running = start_server(app)
        try:
            httpx.post(
                f"{running.base_url}/printer/print/start", params={"filename": REMOTE}
            )

            reset = httpx.post(
                f"{running.base_url}/printer/gcode/script",
                params={"script": "SDCARD_RESET_FILE"},
            )

            assert reset.status_code == 400
            assert state.sim.state == "printing"
        finally:
            running.stop()


def _seed(
    db_session: Session, base_url: str, *, selected_plan: bool = False
) -> tuple[int, int]:
    model = build_model(db_session, name="Mock", slug="mock-model", hash="z" * 64)

    f = build_file(
        db_session,
        model,
        path="/data/demo.gcode",
        filename=REMOTE,
        file_type=FileType.GCODE,
        version=1,
        size_bytes=100,
        sha256="y" * 64,
    )

    printer = build_printer(db_session, name="Mock", moonraker_url=base_url)
    requester = build_user(db_session, superuser=True) if selected_plan else None
    if selected_plan:
        build_plain_demand(db_session, f, ESTIMATE_G)

    job = build_print_job(
        db_session,
        f,
        printer_id=printer.id,
        remote_filename=REMOTE,
        state=PrintJobState.UPLOADING if selected_plan else PrintJobState.STARTED,
        spool_id=1,
        requested_by=requester.id if requester else None,
    )

    runtime_config.set_spoolman_enabled(db_session, True)
    runtime_config.set_spoolman_write_enabled(db_session, True)
    runtime_config.set_spoolman_config(db_session, base_url=f"{base_url}/spoolman")

    db_session.commit()

    return printer.id, job.id


async def _start_selected_print(client: httpx.AsyncClient, job_id: int) -> None:
    with get_session_factory().scoped_session() as session:
        job = session.get_one(PrintJob, job_id)
        assert job.requested_by is not None and job.printer_id is not None
        printer = session.get_one(Printer, job.printer_id)
        actor = session.get_one(User, job.requested_by)
        edit, config = spoolman_editing.read(session)
        target = spoolman_editing.inventory_target(edit, config)
        plan = print_spools.plan_from_legacy(1, None, 1)
        admission = await fleet.observe_admission(
            session,
            actor,
            file_id=job.file_id,
            plate_index=None,
            plate_resolved=True,
            plan=plan,
            selection_target=target,
        )
        assert admission is not None
        proof = fleet.lock_admission(session, actor, admission, target, job.printer_id)
        assert dispatch_leases.acquire(session, job.printer_id, job_id)
        print_spools.stage_plan(session, job, plan, selection_target=proof)
        fleet.stage_stock_admission(session, job, plan, proof, admission, direct=True)
        session.commit()
        session.refresh(job)
        start = dispatch_leases.stock_start_for(
            job,
            printer,
            admission.actor,
            printer_version=printer.edit_version,
            artifact_sha256=admission.file_hash,
        )
        attempt = dispatch_leases.DispatchAttempt.of(job)
    observation = await spool_reservations.observe(start.actor, start.selection_target)
    requested_at = await asyncio.to_thread(
        dispatch_leases.begin_start, attempt, stock=start, observation=observation
    )
    response = await client.post("/printer/print/start", params={"filename": REMOTE})
    response.raise_for_status()
    with get_session_factory().scoped_session() as session:
        assert dispatch_leases.confirm_start(session, job_id, requested_at)
        session.commit()


async def _run_hub(printer_id: int, body, *, wait_for_live_idle: bool = False) -> None:
    """Run the real ``PrinterHub`` WS loop for one printer while ``body`` drives it.

    ``body`` is an async callback that issues HTTP commands against the mock and
    waits on job state; the hub task is always torn down afterward.
    """
    registry = build_provider_registry()
    hub = PrinterHub(
        provider_builder=lambda printer: get_provider_client(printer, registry=registry)
    )
    live_idle = asyncio.Event()
    idle_reports = 0

    async def observe(message):
        nonlocal idle_reports
        if message.get("data", {}).get("print_stats", {}).get("state") == "standby":
            idle_reports += 1
            if idle_reports >= 2:
                live_idle.set()

    if wait_for_live_idle:
        await hub.bus.subscribe(hub._channel(printer_id), observe)
    stop = asyncio.Event()
    task = asyncio.create_task(hub._run_printer(printer_id, stop))
    try:
        if wait_for_live_idle:
            await asyncio.wait_for(live_idle.wait(), timeout=6)
        await body()
    finally:
        stop.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _wait_job_state(
    job_id: int, *states: PrintJobState, timeout: float = 20.0
) -> PrintJobState:
    """Poll the DB until the job reaches one of ``states`` (or fail loudly)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with get_session_factory().session() as s:
                job = s.get(PrintJob, job_id)
                if job is not None and job.state in states:
                    return job.state
        except OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
        await asyncio.sleep(0.1)
    raise AssertionError(f"job {job_id} never reached {states}")


def _open_print(printer_id: int) -> str | None:
    with get_session_factory().session() as session:
        return session.exec(
            select(PrintJob.remote_filename).where(
                PrintJob.printer_id == printer_id,
                PrintJob.state == PrintJobState.PRINTING,
            )
        ).one_or_none()


class TestStart:
    def test_a_completed_print_draws_down_the_linked_spool(
        self, db_session: Session
    ) -> None:
        app, state = create_app(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=1.5,
            native_spoolman=False,
            moonraker_instance_id="2" * 32,
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url, selected_plan=True)
            start_weight = state.spools[1]["remaining_weight"]

            async def drive() -> None:
                async def print_from_idle() -> None:
                    async with httpx.AsyncClient(base_url=running.base_url) as printer:
                        await _start_selected_print(printer, job_id)
                    await _wait_job_state(job_id, PrintJobState.COMPLETED)
                    async with asyncio.timeout(5):
                        while state.spoolman_use_count == 0:
                            await asyncio.sleep(0.01)

                await _run_hub(printer_id, print_from_idle, wait_for_live_idle=True)

            asyncio.run(drive())

            with get_session_factory().session() as session:
                job = session.get_one(PrintJob, job_id)
                assert job.state == PrintJobState.COMPLETED
                assert job.filament_used_mm == 1000.0
                assert job.filament_used_g and job.filament_used_g > 0
                assert job.filament_used_g != pytest.approx(ESTIMATE_G)
                assert state.spools[1]["remaining_weight"] == pytest.approx(
                    start_weight - job.filament_used_g
                )
            assert state.spoolman_use_count == 1
        finally:
            running.stop()


class TestPause:
    def test_pause_then_resume_runs_to_completion(self, db_session: Session) -> None:
        """Pause mid-print is reflected as PAUSED; resuming runs through to COMPLETED."""
        app, _state = create_app(total_mm=1000.0, total_seconds=10.0, print_seconds=4.0)
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)

            async def _drive() -> None:
                async with httpx.AsyncClient(base_url=running.base_url) as http:
                    await http.post("/printer/print/start", params={"filename": REMOTE})

                    async def body() -> None:
                        await http.post("/printer/print/pause")
                        await _wait_job_state(job_id, PrintJobState.PAUSED)
                        await http.post("/printer/print/resume")
                        await _wait_job_state(job_id, PrintJobState.COMPLETED)

                    await _run_hub(printer_id, body)

            asyncio.run(_drive())

            with get_session_factory().session() as s:
                job = s.exec(select(PrintJob).where(PrintJob.id == job_id)).one()
                assert job.state == PrintJobState.COMPLETED
                assert job.finished_at is not None
        finally:
            running.stop()


class TestExternalInterruption:
    @pytest.mark.parametrize("paused", [False, True], ids=["printing", "paused"])
    def test_a_shutdown_ends_the_job_with_the_reason_klipper_gives(
        self, db_session: Session, paused: bool
    ) -> None:
        """Klipper goes on showing the print as paused, only ``webhooks`` tells."""
        app, state = create_app(total_mm=1000.0, total_seconds=600, print_seconds=600)
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)

            async def _drive() -> None:
                async with httpx.AsyncClient(base_url=running.base_url) as http:
                    await http.post("/printer/print/start", params={"filename": REMOTE})

                    async def body() -> None:
                        await _wait_job_state(job_id, PrintJobState.PRINTING)
                        if paused:
                            await http.post("/printer/print/pause")
                            await _wait_job_state(job_id, PrintJobState.PAUSED)
                        state.shut_down(HEATER_FAULT)
                        await _wait_job_state(job_id, PrintJobState.FAILED, timeout=5.0)

                    await _run_hub(printer_id, body)

            asyncio.run(_drive())

            with get_session_factory().session() as s:
                job = s.exec(select(PrintJob).where(PrintJob.id == job_id)).one()
                assert job.state == PrintJobState.FAILED
                assert job.error == HEATER_FAULT
                assert job.finished_at is not None
                failure = s.exec(select(PrintFailure)).one()
                assert failure.category is FailureCategory.FIRMWARE_ERROR
                assert s.get_one(Printer, printer_id).status is PrinterStatus.OFFLINE
        finally:
            running.stop()


class TestKlipperRestart:
    def test_the_next_print_is_followed_on_the_same_connection(
        self, db_session: Session
    ) -> None:
        app, state = create_app(
            total_mm=1000.0, total_seconds=600.0, print_seconds=600.0
        )
        running = start_server(app)
        printer = build_printer(db_session, moonraker_url=running.base_url)
        printer_id = stored_id(printer)
        messages: list[dict[str, Any]] = []
        hub = PrinterHub(
            provider_builder=lambda row: get_provider_client(
                row, registry=build_provider_registry()
            )
        )

        async def observe(message: dict[str, Any]) -> None:
            messages.append(message)

        async def reported(state_name: str, filename: str) -> None:
            async with asyncio.timeout(10):
                while True:
                    stats = hub.snapshots.get(printer_id, {}).get("print_stats", {})
                    if (stats.get("state"), stats.get("filename")) == (
                        state_name,
                        filename,
                    ):
                        return
                    await asyncio.sleep(0.02)

        async def drive() -> None:
            await hub.bus.subscribe(hub._channel(printer_id), observe)
            await hub.add_printer(printer_id)
            try:
                state.start("first.gcode")
                await reported("printing", "first.gcode")
                state.advance(600)
                await reported("complete", "first.gcode")
                state.stop_klipper()
                state.start_klipper()
                await reported("standby", "")
                state.start("second.gcode")
                await reported("printing", "second.gcode")
                async with asyncio.timeout(10):
                    while _open_print(printer_id) != "second.gcode":
                        await asyncio.sleep(0.05)
            finally:
                await hub.remove_printer(printer_id)

        try:
            asyncio.run(drive())
        finally:
            running.stop()

        assert "offline" not in {message["type"] for message in messages}


class TestMoonrakerRestart:
    @pytest.mark.parametrize("crashed", [False, True], ids=["orderly stop", "crash"])
    def test_a_print_it_leaves_running_stays_one_job(
        self, db_session: Session, crashed: bool
    ) -> None:
        """Moonraker closes its history job, and Klipper goes on with the print."""
        app, state = create_app(
            total_mm=1000.0, total_seconds=600.0, print_seconds=600.0
        )
        running = start_server(app)
        registry = build_provider_registry()

        async def read_history() -> list[PrintJobState]:
            report = await asyncio.to_thread(
                history_sync.sync_printer,
                printer_id,
                lambda printer: get_provider_client(printer, registry=registry),
            )
            assert report.error is None
            with get_session_factory().session() as session:
                return [
                    PrintJobState(job.state) for job in session.exec(select(PrintJob))
                ]

        async def named() -> None:
            async with asyncio.timeout(10):
                while _recorded_runs()[0][0] is None:
                    await asyncio.sleep(0.05)

        try:
            printer_id, job_id = _seed(db_session, running.base_url)
            seen: list[list[PrintJobState]] = []

            async def body() -> None:
                await named()
                state.advance(120)
                state.restart_moonraker(crashed=crashed)
                await asyncio.sleep(2)
                seen.append(await read_history())
                state.advance(600)
                await _wait_job_state(job_id, PrintJobState.COMPLETED)
                seen.append(await read_history())

            state.start(REMOTE)
            asyncio.run(_run_hub(printer_id, body))
        finally:
            running.stop()

        assert seen == [[PrintJobState.PRINTING], [PrintJobState.COMPLETED]]
        with get_session_factory().session() as session:
            attempt = session.exec(select(ProductionAttempt)).one()
            job = session.get_one(PrintJob, job_id)
            assert attempt.finished_at == job.finished_at
            assert attempt.actual_duration_s == job.actual_duration_s


class TestCancel:
    @pytest.fixture
    def cancellable_print(self):
        app, state = create_app()
        clock = [0.0]
        state.sim = PrintSim(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=5.0,
            monotonic=lambda: clock[0],
        )
        return app, state, clock

    def test_a_cancelled_print_leaves_the_spool_untouched(
        self, cancellable_print, db_session: Session
    ) -> None:
        """A cancelled print finishes as CANCELLED and writes no usage to Spoolman."""
        app, state, clock = cancellable_print
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url, selected_plan=True)
            start_weight = state.spools[1]["remaining_weight"]

            async def _drive() -> None:
                async with httpx.AsyncClient(base_url=running.base_url) as http:

                    async def body() -> None:
                        await _start_selected_print(http, job_id)
                        clock[0] = 1.25
                        await _wait_job_state(job_id, PrintJobState.PRINTING)
                        await http.post("/printer/print/cancel")
                        await _wait_job_state(job_id, PrintJobState.CANCELLED)

                    await _run_hub(printer_id, body, wait_for_live_idle=True)

            asyncio.run(_drive())

            with get_session_factory().session() as s:
                job = s.exec(select(PrintJob).where(PrintJob.id == job_id)).one()
                assert job.state == PrintJobState.CANCELLED
                assert job.finished_at is not None

            assert state.spoolman_use_count == 0
            assert state.spools[1]["remaining_weight"] == start_weight
        finally:
            running.stop()

    def test_a_print_cancelled_at_the_printer_keeps_how_far_it_got(
        self, cancellable_print, db_session: Session
    ) -> None:
        """Klipper reports no progress from the moment it cancels."""
        app, state, clock = cancellable_print
        running = start_server(app)
        try:
            printer = build_printer(db_session, moonraker_url=running.base_url)
            state.start("somebody-elses.gcode")
            clock[0] = 1.25

            def recorded() -> list[tuple[PrintJobState, float]]:
                with get_session_factory().session() as session:
                    jobs = session.exec(select(PrintJob)).all()
                    return [(PrintJobState(job.state), job.progress) for job in jobs]

            async def body() -> None:
                async with asyncio.timeout(10):
                    while not recorded():
                        await asyncio.sleep(0.05)
                    state.cancel()
                    while recorded()[0][0] is not PrintJobState.CANCELLED:
                        await asyncio.sleep(0.05)

            asyncio.run(_run_hub(stored_id(printer), body))

            assert recorded() == [(PrintJobState.CANCELLED, pytest.approx(0.25))]
        finally:
            running.stop()

    def test_a_cancel_macro_that_clears_the_file_is_no_failure(
        self, db_session: Session
    ) -> None:
        """Klipper goes from printing to standby without showing the cancel."""
        app, state = create_app(
            total_mm=1000.0,
            total_seconds=600.0,
            print_seconds=600.0,
            cancel_clears_file=True,
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)
            ended: list[PrintJobState] = []

            async def body() -> None:
                state.start(REMOTE)
                async with asyncio.timeout(10):
                    while _recorded_runs()[0][0] is None:
                        await asyncio.sleep(0.05)
                state.cancel()
                ended.append(
                    await _wait_job_state(
                        job_id, PrintJobState.CANCELLED, PrintJobState.FAILED
                    )
                )

            asyncio.run(_run_hub(printer_id, body, wait_for_live_idle=True))
        finally:
            running.stop()

        assert ended == [PrintJobState.CANCELLED]

    def test_a_print_cancelled_in_printstash_keeps_what_it_used(
        self,
        cancellable_print,
        db_session: Session,
        client: TestClient,
        auth_headers: dict[str, str],
    ) -> None:
        app, state, clock = cancellable_print
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url, selected_plan=True)
            start_weight = state.spools[1]["remaining_weight"]

            async def _measured() -> None:
                async with asyncio.timeout(20):
                    while True:
                        with get_session_factory().session() as session:
                            job = session.get_one(PrintJob, job_id)
                            if job.filament_used_mm == state.sim.filament_used():
                                return
                        await asyncio.sleep(0.1)

            async def _drive() -> None:
                async with httpx.AsyncClient(base_url=running.base_url) as http:

                    async def body() -> None:
                        await _start_selected_print(http, job_id)
                        clock[0] = 1.25
                        await _wait_job_state(job_id, PrintJobState.PRINTING)
                        response = await asyncio.to_thread(
                            client.post,
                            f"/api/v1/printers/{printer_id}/cancel",
                            headers=auth_headers,
                        )
                        assert response.status_code == 200, response.text
                        await _measured()

                    await _run_hub(printer_id, body, wait_for_live_idle=True)

            asyncio.run(_drive())

            with get_session_factory().session() as session:
                [job] = session.exec(select(PrintJob)).all()
                assert job.state is PrintJobState.CANCELLED
                assert job.filament_used_mm == 250.0
                assert job.filament_used_g is not None and job.filament_used_g > 0
            assert state.spoolman_use_count == 0
            assert state.spools[1]["remaining_weight"] == start_weight
        finally:
            running.stop()


class TestReprintAtThePrinter:
    def test_each_print_keeps_its_own_end_when_reports_are_late(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """History names the second print while the status still shows the first."""
        app, state = create_app(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=600.0,
            report_faults=[ReportFault.LATE],
        )
        running = start_server(app)
        try:
            printer_id, first_id = _seed(db_session, running.base_url)

            pushed: list[str] = []
            report = state.status

            def push(
                objects: Mapping[str, list[str] | None] | None = None,
            ) -> dict[str, Any]:
                status = report(objects)
                if objects is not None:
                    pushed.append(status["print_stats"]["state"])
                return status

            monkeypatch.setattr(state, "status", push)

            async def body() -> None:
                await _wait_job_state(first_id, PrintJobState.PRINTING)
                state.sim.speed = float("inf")
                async with asyncio.timeout(20):
                    while "complete" not in pushed:
                        await asyncio.sleep(0.01)
                state.sim.speed = 1.0
                state.start(REMOTE)
                await _wait_job_state(first_id, PrintJobState.COMPLETED)
                expected = [
                    ("000001", PrintJobState.COMPLETED),
                    ("000002", PrintJobState.PRINTING),
                ]
                deadline = time.time() + 20
                while (runs := _recorded_runs()) != expected:
                    assert time.time() < deadline, runs
                    await asyncio.sleep(0.1)

            state.start(REMOTE)
            asyncio.run(_run_hub(printer_id, body))
        finally:
            running.stop()


def _recorded_runs() -> list[tuple[str | None, PrintJobState]]:
    with get_session_factory().session() as session:
        jobs = session.exec(select(PrintJob).order_by(col(PrintJob.id))).all()
        return [(job.provider_job_id, job.state) for job in jobs]


class TestStatusSubscription:
    @pytest.mark.asyncio
    async def test_moonraker_provider_surfaces_a_live_connection_loss(self, db_session):
        fake, _state = create_app()
        running = start_server(fake)
        printer = build_printer(db_session, moonraker_url=running.base_url)
        provider = get_provider_client(printer, registry=build_provider_registry())
        subscribed = asyncio.Event()

        async def on_status(_status):
            subscribed.set()

        async def observe():
            with pytest.raises(ProviderError, match="moonraker websocket disconnected"):
                await asyncio.wait_for(provider.subscribe_status(on_status), timeout=8)

        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(observe())
                await asyncio.wait_for(subscribed.wait(), timeout=5)

                await asyncio.to_thread(running.stop)
        finally:
            running.stop()


class TestTuningSubscription:
    @pytest.mark.asyncio
    async def test_moonraker_stream_reports_tuned_overrides_from_firmware(self):
        from printstash_core.printers import TuningControl

        fake, _state = create_app()
        running = start_server(fake)
        try:
            client = MoonrakerClient(running.base_url)
            received = asyncio.Event()
            subscribed = asyncio.Event()

            async def on_snapshot(snapshot):
                if not subscribed.is_set():
                    assert snapshot.gcode_move.absolute_coordinates is True
                    assert snapshot.gcode_move.absolute_extrude is True
                    assert snapshot.extruder.can_extrude is False
                    assert snapshot.axis_maximum == (250, 250, 250, 0)
                    subscribed.set()
                if snapshot.gcode_move.speed_factor == 1.25:
                    received.set()

            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(
                    client.subscribe_snapshots(on_snapshot, stop_event=received)
                )
                await asyncio.wait_for(subscribed.wait(), timeout=5)
                await client.tune(TuningControl.SPEED, 125)
                await asyncio.wait_for(received.wait(), timeout=5)
        finally:
            running.stop()
