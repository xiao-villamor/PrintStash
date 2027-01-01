"""End-to-end pipeline test against the mock OctoPrint service.

Boots the mock on a real socket, runs the real ``PrinterHub`` polling loop
against it, and asserts the full chain: simulated print -> job COMPLETED.
No provider mocking — exercises ``OctoPrintClient`` for real over HTTP.
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta

import pytest
from printstash_core.printers.models import CHAMBER_SENSOR
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    FileType,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.db.session import get_session_factory
from app.modules.printing.dispatch_readiness import (
    StartRefused,
    require_ready_to_start,
)
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
    status_from_reply,
)
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    build_printer,
    printer_config,
)
from tests.fakes.mock_octoprint import PrinterLink, create_app
from tests.fakes.printer_hub import build_hub
from tests.fakes.server import start_server


@pytest.fixture(autouse=True)
def _use_threaded_db(threaded_hub_db: None) -> None:
    """Runs the real PrinterHub against a genuinely concurrent-safe test DB.

    See ``threaded_hub_db`` in tests/conftest.py — this file drives real
    asyncio.to_thread DB writes racing the test's own main-thread reads.
    """


REMOTE = "demo.gcode"
API_KEY = "octo-test-key"
REGISTRY = build_provider_registry()


def _seed(
    db_session: Session, base_url: str, *, remote: str = REMOTE
) -> tuple[int, int]:
    model = build_model(db_session, name="Mock", slug="mock-octo-model", hash="o" * 64)

    f = build_file(
        db_session,
        model,
        path="/data/demo.gcode",
        filename=REMOTE,
        file_type=FileType.GCODE,
        version=1,
        size_bytes=100,
        sha256="p" * 64,
    )

    printer = build_printer(
        db_session,
        name="Mock OctoPrint",
        provider=PrinterProvider.OCTOPRINT,
        octoprint_url=base_url,
        octoprint_api_key=API_KEY,
    )

    job = build_print_job(
        db_session,
        f,
        printer_id=printer.id,
        remote_filename=remote,
        state=PrintJobState.STARTED,
    )

    return printer.id, job.id


async def _run_hub(printer_id: int, body) -> None:
    hub = build_hub(
        provider_builder=lambda printer: get_provider_client(printer, registry=REGISTRY)
    )
    stop = asyncio.Event()
    task = asyncio.create_task(hub._run_printer(printer_id, stop))
    try:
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


class TestQueryStatus:
    def test_reads_live_telemetry_over_http(self) -> None:
        app, sim = create_app(
            total_seconds=90, print_seconds=90, api_key=API_KEY, chamber=(32.5, 40)
        )
        sim.start(REMOTE)
        sim.pause()
        running = start_server(app)
        try:
            printer = printer_config(
                "OctoPrint",
                provider=PrinterProvider.OCTOPRINT,
                octoprint_url=running.base_url,
                octoprint_api_key=API_KEY,
            )
            client = get_provider_client(printer, registry=REGISTRY)

            status = status_from_reply(asyncio.run(client.query_status()))

            assert status is not None
            assert status[CHAMBER_SENSOR] == {"temperature": 32.5, "target": 40}
            stats = status["print_stats"]
            assert isinstance(stats, dict)
            assert stats["remaining_minutes"] == 2
        finally:
            running.stop()

    @pytest.mark.parametrize("link", list(PrinterLink)[1:])
    def test_reports_a_printer_that_is_off_as_offline(self, link: PrinterLink) -> None:
        app, _sim = create_app(api_key=API_KEY)
        app.state.link = link
        running = start_server(app)
        try:
            client = get_provider_client(
                printer_config(
                    "OctoPrint",
                    provider=PrinterProvider.OCTOPRINT,
                    octoprint_url=running.base_url,
                    octoprint_api_key=API_KEY,
                ),
                registry=REGISTRY,
            )

            status = status_from_reply(asyncio.run(client.query_status()))

            assert status is not None
            stats = status["print_stats"]
            assert isinstance(stats, dict)
            assert (stats["state"], stats["message"]) == ("shutdown", link.value)
        finally:
            running.stop()


class TestStart:
    @pytest.mark.parametrize("push", [True, False], ids=["push", "polling"])
    @pytest.mark.parametrize("remote", [REMOTE, f"brackets/{REMOTE}"])
    def test_send_print_completes(
        self, db_session: Session, push: bool, remote: str
    ) -> None:
        app, _sim = create_app(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=1.5,
            api_key=API_KEY,
            push=push,
            stored=[remote],
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url, remote=remote)

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    provider = get_provider_client(
                        session.get(Printer, printer_id), registry=REGISTRY
                    )
                await provider.start(remote)
                await _run_hub(
                    printer_id, lambda: _wait_job_state(job_id, PrintJobState.COMPLETED)
                )

            asyncio.run(_drive())

            with get_session_factory().session() as s:
                jobs = s.exec(select(PrintJob)).all()
                assert [(job.id, job.state) for job in jobs] == [
                    (job_id, PrintJobState.COMPLETED)
                ]
        finally:
            running.stop()


class TestRepeatedAtThePrinter:
    @pytest.mark.parametrize("push", [True, False], ids=["push", "polling"])
    def test_the_same_file_printed_twice_is_two_prints(
        self, db_session: Session, push: bool
    ) -> None:
        app, sim = create_app(
            total_seconds=10.0,
            print_seconds=3.0,
            finishing_seconds=0.5,
            api_key=API_KEY,
            push=push,
            stored=[REMOTE],
        )
        running = start_server(app)
        try:
            printer_id, first_id = _seed(db_session, running.base_url)

            async def body() -> None:
                await _wait_job_state(first_id, PrintJobState.COMPLETED)
                await asyncio.sleep(3.0)
                sim.start(REMOTE)
                deadline = time.time() + 20
                while len(self._completed()) < 2 and time.time() < deadline:
                    await asyncio.sleep(0.1)
                await asyncio.sleep(3.0)

            sim.start(REMOTE)
            asyncio.run(_run_hub(printer_id, body))

            assert self._completed() == ["vault", "external"]
            with get_session_factory().session() as session:
                assert len(session.exec(select(PrintJob)).all()) == 2
        finally:
            running.stop()

    @staticmethod
    def _completed() -> list[str]:
        with get_session_factory().session() as session:
            return [
                job.source
                for job in session.exec(select(PrintJob).order_by(PrintJob.id))
                if job.state is PrintJobState.COMPLETED
            ]


class TestConnectedWhileFinishing:
    """The connection opened after ``PrintDone`` and before the printer rested."""

    @pytest.mark.parametrize("push", [True, False], ids=["push", "polling"])
    @pytest.mark.parametrize(
        "recorded", [PrintJobState.COMPLETED, PrintJobState.PRINTING]
    )
    def test_the_print_that_ended_stays_one_job(
        self, db_session: Session, push: bool, recorded: PrintJobState
    ) -> None:
        app, sim = create_app(
            finishing_seconds=600, api_key=API_KEY, push=push, stored=[REMOTE]
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)
            now = utcnow()
            job = db_session.get_one(PrintJob, job_id)
            job.state = recorded
            job.started_at = now - timedelta(minutes=5)
            if recorded is PrintJobState.COMPLETED:
                job.finished_at = now
            db_session.add(job)
            db_session.commit()
            sim.start(REMOTE)
            sim.speed = float("inf")
            assert sim.progress() == 1.0
            client = get_provider_client(
                db_session.get_one(Printer, printer_id), registry=REGISTRY
            )

            async def body() -> None:
                await _wait_job_state(job_id, PrintJobState.COMPLETED)
                await asyncio.sleep(3.0)
                with pytest.raises(StartRefused, match="printer_busy"):
                    await require_ready_to_start(client)

            asyncio.run(_run_hub(printer_id, body))

            with get_session_factory().session() as session:
                jobs = session.exec(select(PrintJob)).all()
                assert [(row.id, row.state) for row in jobs] == [
                    (job_id, PrintJobState.COMPLETED)
                ]
        finally:
            running.stop()


class TestNamesFromBefore:
    def test_a_print_in_a_folder_during_the_update_stays_one_job(
        self, db_session: Session
    ) -> None:
        """PrintStash used to record such a print without its folder."""
        remote = f"brackets/{REMOTE}"
        app, _sim = create_app(
            total_seconds=10.0, print_seconds=1.5, api_key=API_KEY, stored=[remote]
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url, remote=REMOTE)
            job = db_session.get(PrintJob, job_id)
            assert job is not None
            job.source, job.state = "external", PrintJobState.PRINTING
            db_session.add(job)
            db_session.commit()

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    printer = session.get(Printer, printer_id)
                    assert printer is not None
                    provider = get_provider_client(printer, registry=REGISTRY)
                await provider.start(remote)
                await _run_hub(
                    printer_id, lambda: _wait_job_state(job_id, PrintJobState.COMPLETED)
                )

            asyncio.run(_drive())

            with get_session_factory().session() as s:
                jobs = s.exec(select(PrintJob)).all()
                assert [(row.id, row.remote_filename) for row in jobs] == [
                    (job_id, remote)
                ]
        finally:
            running.stop()


class TestLostConnection:
    @pytest.mark.parametrize("push", [True, False], ids=["push", "polling"])
    def test_a_print_cut_off_fails_its_job(
        self, db_session: Session, push: bool
    ) -> None:
        app, _sim = create_app(
            print_seconds=600, api_key=API_KEY, push=push, stored=[REMOTE]
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    printer = session.get(Printer, printer_id)
                    assert printer is not None
                    provider = get_provider_client(printer, registry=REGISTRY)
                await provider.start(REMOTE)

                async def body() -> None:
                    await _wait_job_state(job_id, PrintJobState.PRINTING)
                    app.state.link = PrinterLink.LOST
                    if not push:
                        await asyncio.sleep(2.5)
                        app.state.link = PrinterLink.OPERATIONAL
                    await _wait_job_state(job_id, PrintJobState.FAILED)

                await _run_hub(printer_id, body)

            asyncio.run(_drive())

            db_session.expire_all()
            job = db_session.get(PrintJob, job_id)
            assert job is not None
            assert job.error in (None, PrinterLink.LOST, PROVIDER_JOB_DISAPPEARED)
        finally:
            running.stop()


class TestFailedPrint:
    def test_names_no_reason_that_octoprint_did_not_give(
        self, db_session: Session
    ) -> None:
        app, sim = create_app(print_seconds=600, api_key=API_KEY, stored=[REMOTE])
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    printer = session.get(Printer, printer_id)
                    assert printer is not None
                    provider = get_provider_client(printer, registry=REGISTRY)
                await provider.start(REMOTE)

                async def body() -> None:
                    await _wait_job_state(job_id, PrintJobState.PRINTING)
                    sim.fail()
                    await _wait_job_state(job_id, PrintJobState.FAILED)

                await _run_hub(printer_id, body)

            asyncio.run(_drive())

            db_session.expire_all()
            job = db_session.get(PrintJob, job_id)
            assert job is not None
            assert job.error is None
        finally:
            running.stop()


class TestCutOffWhilePaused:
    def test_the_job_fails(self, db_session: Session) -> None:
        """OctoPrint announces no end for a print that was paused."""
        app, sim = create_app(print_seconds=600, api_key=API_KEY, stored=[REMOTE])
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    printer = session.get(Printer, printer_id)
                    assert printer is not None
                    provider = get_provider_client(printer, registry=REGISTRY)
                await provider.start(REMOTE)

                async def body() -> None:
                    await _wait_job_state(job_id, PrintJobState.PRINTING)
                    sim.pause()
                    await _wait_job_state(job_id, PrintJobState.PAUSED)
                    app.state.link = PrinterLink.LOST
                    await _wait_job_state(job_id, PrintJobState.FAILED)

                await _run_hub(printer_id, body)

            asyncio.run(_drive())
        finally:
            running.stop()


class TestCancel:
    def test_cancel_marks_job_cancelled(self, db_session: Session) -> None:
        app, sim = create_app(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=5.0,
            api_key=API_KEY,
            stored=[REMOTE],
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    provider = get_provider_client(
                        session.get(Printer, printer_id), registry=REGISTRY
                    )
                await provider.start(REMOTE)

                async def body() -> None:
                    await _wait_job_state(job_id, PrintJobState.PRINTING)
                    await provider.cancel()
                    await _wait_job_state(job_id, PrintJobState.CANCELLED)

                await _run_hub(printer_id, body)

            asyncio.run(_drive())

            with get_session_factory().session() as s:
                job = s.exec(select(PrintJob).where(PrintJob.id == job_id)).one()
                assert job.state == PrintJobState.CANCELLED
        finally:
            running.stop()


class TestRaises:
    def test_invalid_api_key_raises_authentication_error(
        self, db_session: Session
    ) -> None:
        from app.modules.printing.printer_provider import (
            ProviderError,
            get_provider_client,
        )

        app, _sim = create_app(total_mm=1000.0, total_seconds=10.0, api_key=API_KEY)
        running = start_server(app)
        try:
            printer = printer_config(
                "Bad key",
                provider=PrinterProvider.OCTOPRINT,
                octoprint_url=running.base_url,
                octoprint_api_key="wrong-key",
            )
            client = get_provider_client(printer, registry=REGISTRY)

            async def _query() -> None:
                with pytest.raises(ProviderError) as exc_info:
                    await client.query_status()
                assert exc_info.value.code == "provider_authentication_failed"

            asyncio.run(_query())
        finally:
            running.stop()


class TestResume:
    def test_pause_then_resume_runs_to_completion(self, db_session: Session) -> None:
        app, sim = create_app(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=4.0,
            api_key=API_KEY,
            stored=[REMOTE],
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(db_session, running.base_url)

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    provider = get_provider_client(
                        session.get(Printer, printer_id), registry=REGISTRY
                    )
                await provider.start(REMOTE)

                async def body() -> None:
                    await provider.pause()
                    await _wait_job_state(job_id, PrintJobState.PAUSED)
                    await provider.resume()
                    await _wait_job_state(job_id, PrintJobState.COMPLETED)

                await _run_hub(printer_id, body)

            asyncio.run(_drive())

            with get_session_factory().session() as s:
                job = s.exec(select(PrintJob).where(PrintJob.id == job_id)).one()
                assert job.state == PrintJobState.COMPLETED
        finally:
            running.stop()
