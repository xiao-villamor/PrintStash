"""End-to-end pipeline tests against the mock PrusaLink service.

Boots the mock on a real socket in both credential modes, runs the real
``PrinterHub`` polling loop against it, and asserts the full chain:
simulated print -> job COMPLETED. No provider mocking — exercises
``PrusaLinkClient`` for real over HTTP, including the real MD5 digest
handshake ``httpx.DigestAuth`` performs.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import Request, Response
from printstash_core_testkit.print_sim import PrintSim
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    File,
    FileType,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.session import get_session_factory
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    ProviderError,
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
from tests.fakes.mock_prusalink import create_app
from tests.fakes.server import start_server


@pytest.fixture(autouse=True)
def _use_threaded_db(threaded_hub_db: None) -> None:
    """Runs the real PrinterHub against a genuinely concurrent-safe test DB.

    See ``threaded_hub_db`` in tests/conftest.py — this file drives real
    asyncio.to_thread DB writes racing the test's own main-thread reads.
    """


REMOTE = "demo.gcode"
LONG_NAME = "Gear bracket_0.2mm_PLA__vault-f7-0123456789ab.bgcode"
API_KEY = "prusa-test-key"
REGISTRY = build_provider_registry()
USERNAME = "maker"
PASSWORD = "s3cret"


@pytest.fixture
def buddy_prusalink() -> Iterator[tuple[PrinterProviderClient, PrintSim]]:
    app, sim = create_app(auth_mode="api_key", api_key=API_KEY, storage_path="/usb")
    running = start_server(app)
    try:
        provider = get_provider_client(
            printer_config(
                "Core One",
                provider=PrinterProvider.PRUSALINK,
                prusalink_url=running.base_url,
                prusalink_auth_mode="api_key",
                prusalink_api_key=API_KEY,
            ),
            registry=REGISTRY,
        )
        yield provider, sim
    finally:
        running.stop()


def _seed(
    db_session: Session, base_url: str, *, auth_mode: str, remote: str = REMOTE
) -> tuple[int, int]:
    model = build_model(
        db_session,
        name="Mock",
        slug=f"mock-prusa-{auth_mode}",
        hash=("q" if auth_mode == "api_key" else "r") * 64,
    )

    f = build_file(
        db_session,
        model,
        path="/data/demo.gcode",
        filename=REMOTE,
        file_type=FileType.GCODE,
        version=1,
        size_bytes=100,
        sha256=("s" if auth_mode == "api_key" else "t") * 64,
    )

    printer = build_printer(
        db_session,
        name=f"Mock PrusaLink ({auth_mode})",
        provider=PrinterProvider.PRUSALINK,
        prusalink_url=base_url,
        prusalink_auth_mode=auth_mode,
        prusalink_api_key=API_KEY if auth_mode == "api_key" else None,
        prusalink_username=USERNAME if auth_mode == "digest" else None,
        prusalink_password=PASSWORD if auth_mode == "digest" else None,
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
    hub = PrinterHub(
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


class TestStart:
    @pytest.mark.parametrize("auth_mode", ["api_key", "digest"])
    def test_send_print_completes(self, db_session: Session, auth_mode: str) -> None:
        kwargs = (
            {"api_key": API_KEY}
            if auth_mode == "api_key"
            else {"username": USERNAME, "password": PASSWORD}
        )
        app, sim = create_app(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=1.5,
            auth_mode=auth_mode,
            **kwargs,
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(
                db_session, running.base_url, auth_mode=auth_mode
            )

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    provider = get_provider_client(
                        session.get(Printer, printer_id), registry=REGISTRY
                    )
                await provider.start(REMOTE)
                await _run_hub(
                    printer_id, lambda: _wait_job_state(job_id, PrintJobState.COMPLETED)
                )

            asyncio.run(_drive())

            with get_session_factory().session() as s:
                job = s.exec(select(PrintJob).where(PrintJob.id == job_id)).one()
                assert job.state == PrintJobState.COMPLETED
        finally:
            running.stop()


class TestClientSetup:
    @pytest.mark.parametrize(
        "auth_mode,kwargs",
        [
            ("api_key", {"api_key": "wrong-key"}),
            ("digest", {"username": USERNAME, "password": "wrong-password"}),
        ],
    )
    def test_invalid_credentials_raise_authentication_error(
        self, db_session: Session, auth_mode: str, kwargs: dict
    ) -> None:
        real_kwargs = (
            {"api_key": API_KEY}
            if auth_mode == "api_key"
            else {"username": USERNAME, "password": PASSWORD}
        )
        app, _sim = create_app(
            total_mm=1000.0, total_seconds=10.0, auth_mode=auth_mode, **real_kwargs
        )
        running = start_server(app)
        try:
            printer = printer_config(
                "Bad creds",
                provider=PrinterProvider.PRUSALINK,
                prusalink_url=running.base_url,
                prusalink_auth_mode=auth_mode,
                prusalink_api_key=kwargs.get("api_key"),
                prusalink_username=kwargs.get("username"),
                prusalink_password=kwargs.get("password"),
            )
            client = get_provider_client(printer, registry=REGISTRY)

            async def _query() -> None:
                with pytest.raises(ProviderError) as exc_info:
                    await client.query_status()
                assert exc_info.value.code == "provider_authentication_failed"

            asyncio.run(_query())
        finally:
            running.stop()


class TestQueryStatus:
    def test_reads_printer_telemetry_over_prusalink(
        self, buddy_prusalink: tuple[PrinterProviderClient, PrintSim]
    ) -> None:
        provider, sim = buddy_prusalink
        sim.start(REMOTE)
        sim.pause()

        status = status_from_reply(asyncio.run(provider.query_status()))

        assert status is not None
        stats = status["print_stats"]
        assert isinstance(stats, dict)
        assert stats["remaining_minutes"] == 10
        assert status["gcode_move"] == {"speed_factor": 1.0, "extrude_factor": 0.95}


class TestBuddyStorage:
    def test_lists_files_from_the_advertised_usb_root(
        self, buddy_prusalink: tuple[PrinterProviderClient, PrintSim]
    ) -> None:
        provider, _sim = buddy_prusalink

        files = asyncio.run(provider.list_files())

        assert {item["path"] for item in files} == {"existing.gcode", "demo.gcode"}

    def test_uploads_to_the_advertised_usb_root(
        self,
        buddy_prusalink: tuple[PrinterProviderClient, PrintSim],
        tmp_path,
    ) -> None:
        provider, _sim = buddy_prusalink
        source = tmp_path / "core-one.gcode"
        source.write_bytes(b"G28\n")

        asyncio.run(provider.upload(source, source.name))

        files = asyncio.run(provider.list_files())
        assert source.name in {item["path"] for item in files}

    def test_starts_a_file_from_the_advertised_usb_root(
        self, buddy_prusalink: tuple[PrinterProviderClient, PrintSim]
    ) -> None:
        provider, _sim = buddy_prusalink

        asyncio.run(provider.start("existing.gcode"))

        status = asyncio.run(provider.query_status())
        assert status["result"]["status"]["print_stats"]["filename"] == "existing.gcode"

    def test_deletes_a_file_from_the_advertised_usb_root(
        self, buddy_prusalink: tuple[PrinterProviderClient, PrintSim]
    ) -> None:
        provider, _sim = buddy_prusalink

        asyncio.run(provider.delete_file("existing.gcode"))

        files = asyncio.run(provider.list_files())
        assert "existing.gcode" not in {item["path"] for item in files}


class TestBuddyPrintNames:
    """Buddy firmware names a file by its 8.3 name, and by its own name beside it."""

    @pytest.mark.parametrize("auth_mode", ["api_key", "digest"])
    @pytest.mark.parametrize("remote", [LONG_NAME, f"PARTS/{LONG_NAME}"])
    def test_a_print_completes_the_job_that_started_it(
        self, db_session: Session, auth_mode: str, remote: str
    ) -> None:
        app, _sim = create_app(
            total_seconds=10.0,
            print_seconds=1.5,
            auth_mode=auth_mode,
            api_key=API_KEY,
            username=USERNAME,
            password=PASSWORD,
            storage_path="/usb",
            stored=[remote],
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(
                db_session, running.base_url, auth_mode=auth_mode, remote=remote
            )

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    printer = session.get(Printer, printer_id)
                    assert printer is not None
                    provider = get_provider_client(printer, registry=REGISTRY)
                listed = {item["path"] for item in await provider.list_files()}
                assert remote in listed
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

    @pytest.mark.parametrize("storage_path", ["/usb", "/local"])
    def test_logs_in_once_for_a_listing_of_many_folders(
        self, storage_path: str
    ) -> None:
        stored = [f"SET{number}/part.gcode" for number in range(20)]
        app, _sim = create_app(
            auth_mode="digest",
            username=USERNAME,
            password=PASSWORD,
            storage_path=storage_path,
            stored=stored,
        )
        answers: list[int] = []

        @app.middleware("http")
        async def count(request: Request, call_next: Any) -> Response:
            answer = await call_next(request)
            answers.append(answer.status_code)
            return answer

        running = start_server(app)
        try:
            provider = get_provider_client(
                printer_config(
                    "MK4",
                    provider=PrinterProvider.PRUSALINK,
                    prusalink_url=running.base_url,
                    prusalink_auth_mode="digest",
                    prusalink_username=USERNAME,
                    prusalink_password=PASSWORD,
                ),
                registry=REGISTRY,
            )

            files = asyncio.run(provider.list_files())

            assert len(files) == len(stored) + 2
            assert answers.count(401) == 1
            assert answers.count(200) == len(stored) + 2
        finally:
            running.stop()

    def test_lists_files_in_folders(self) -> None:
        deep = f"parts/spare parts/{LONG_NAME}"
        app, _sim = create_app(api_key=API_KEY, storage_path="/usb", stored=[deep])
        running = start_server(app)
        try:
            provider = get_provider_client(
                printer_config(
                    "Core One",
                    provider=PrinterProvider.PRUSALINK,
                    prusalink_url=running.base_url,
                    prusalink_auth_mode="api_key",
                    prusalink_api_key=API_KEY,
                ),
                registry=REGISTRY,
            )

            files = asyncio.run(provider.list_files())

            assert {item["path"] for item in files} == {
                "existing.gcode",
                "demo.gcode",
                f"PARTS/SPAREP~1/{LONG_NAME}",
            }
        finally:
            running.stop()


class TestNamesFromBefore:
    """PrintStash used to record the 8.3 name, and those records outlive the update."""

    SHORT_NAME = "GEARBR~1.BGC"

    def _finish(
        self, db_session: Session, recorded: list[dict[str, Any]], *, asked: str
    ) -> list[tuple[str, PrintJobState]]:
        """Print ``LONG_NAME`` to its end over these jobs, and say what they became."""
        app, sim = create_app(
            total_seconds=10.0,
            print_seconds=1.5,
            api_key=API_KEY,
            storage_path="/usb",
            stored=[LONG_NAME],
        )
        running = start_server(app)
        try:
            printer_id, first = _seed(
                db_session, running.base_url, auth_mode="api_key", remote=asked
            )
            started = db_session.get(PrintJob, first)
            assert started is not None
            file = db_session.get(File, started.file_id)
            assert file is not None
            if recorded:
                db_session.delete(started)
                db_session.commit()
            ids = [
                build_print_job(db_session, file, printer_id=printer_id, **fields).id
                for fields in recorded
            ] or [first]

            async def _drive() -> None:
                with get_session_factory().session() as session:
                    printer = session.get(Printer, printer_id)
                    assert printer is not None
                    provider = get_provider_client(printer, registry=REGISTRY)
                await provider.start(asked)

                async def until_the_plate_is_cleared() -> None:
                    assert ids[0] is not None
                    await _wait_job_state(ids[0], PrintJobState.COMPLETED)
                    sim.state = "standby"
                    await asyncio.sleep(2.5)

                await _run_hub(printer_id, until_the_plate_is_cleared)

            asyncio.run(_drive())
            with get_session_factory().session() as s:
                jobs = s.exec(select(PrintJob).order_by(col(PrintJob.id))).all()
                return [(job.remote_filename, job.state) for job in jobs]
        finally:
            running.stop()

    def test_a_print_under_way_during_the_update_stays_one_job(
        self, db_session: Session
    ) -> None:
        watched: dict[str, Any] = {
            "remote_filename": self.SHORT_NAME,
            "source": "external",
            "state": PrintJobState.PRINTING,
            "started_at": utcnow(),
            "provider_job_id": "1",
        }

        assert self._finish(db_session, [watched], asked=LONG_NAME) == [
            (LONG_NAME, PrintJobState.COMPLETED)
        ]

    def test_a_file_listed_before_the_update_completes_its_job(
        self, db_session: Session
    ) -> None:
        assert self._finish(db_session, [], asked=self.SHORT_NAME) == [
            (LONG_NAME, PrintJobState.COMPLETED)
        ]


class TestCancel:
    def test_cancel_marks_job_cancelled(self, db_session: Session) -> None:
        app, sim = create_app(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=5.0,
            auth_mode="api_key",
            api_key=API_KEY,
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(
                db_session, running.base_url, auth_mode="api_key"
            )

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


class TestResume:
    def test_pause_then_resume_runs_to_completion(self, db_session: Session) -> None:
        app, sim = create_app(
            total_mm=1000.0,
            total_seconds=10.0,
            print_seconds=4.0,
            auth_mode="api_key",
            api_key=API_KEY,
        )
        running = start_server(app)
        try:
            printer_id, job_id = _seed(
                db_session, running.base_url, auth_mode="api_key"
            )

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


class TestOriginalBinaryAfterPreview:
    @pytest.mark.bgcode
    def test_preview_then_upload_preserves_bgcode_bytes(self, bgcode_binary, tmp_path):
        import hashlib

        from app.core.config import _overlay
        from app.modules.media import toolpath
        from app.modules.storage.artifact_content import resolve
        from tests.factories import detached_file
        from tests.paths import FIXTURES_DIR

        content = (FIXTURES_DIR / "bgcode/prusaslicer.bgcode").read_bytes()
        source = tmp_path / "original.bgcode"
        source.write_bytes(content)
        artifact = detached_file(
            model_id=1,
            path=str(source),
            original_filename=source.name,
            file_type=FileType.GCODE,
            is_external=True,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        )
        _overlay["bgcode_executable"] = str(bgcode_binary)
        app, _ = create_app(auth_mode="api_key", api_key=API_KEY)
        received = []

        @app.middleware("http")
        async def record_uploaded_body(request: Request, call_next):
            if request.method == "PUT" and request.url.path.startswith(
                "/api/v1/files/local/"
            ):
                received.append(await request.body())
            return await call_next(request)

        running = start_server(app)
        try:
            provider = get_provider_client(
                printer_config(
                    "Prusa preview",
                    provider=PrinterProvider.PRUSALINK,
                    prusalink_url=running.base_url,
                    prusalink_auth_mode="api_key",
                    prusalink_api_key=API_KEY,
                ),
                registry=REGISTRY,
            )

            async def preview_then_send():
                converted = toolpath.convert(artifact, tmp_path)
                assert (
                    converted.read_bytes()
                    == (FIXTURES_DIR / "bgcode/prusaslicer.gcode").read_bytes()
                )
                with resolve(artifact).materialize() as original:
                    await provider.upload(original, "original.bgcode")

            asyncio.run(preview_then_send())
            assert received == [content]
            assert source.read_bytes() == content
        finally:
            running.stop()
