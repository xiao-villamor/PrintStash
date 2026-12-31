"""Live completion and Spoolman balance through the real PrinterHub.

The provider emits scripted status frames and HTTPX uses an in-process wire
transport. Production still parses HTTP responses and commits print outcomes
through its normal worker. No network service is needed.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from printstash_core.printers import LastRun, ProviderRun, RunOutcome
from sqlalchemy import event
from sqlmodel import Session, create_engine, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import (
    FeedHoldReason,
    FilamentProfile,
    File,
    LibraryRevision,
    Printer,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
    SpoolConsumptionReceipt,
    SpoolReservationAttempt,
    SpoolReservationFence,
    StockAttemptState,
    User,
)
from app.db.models.spool_consumption import (
    SpoolConsumptionResolution,
    SpoolConsumptionState,
)
from app.db.session import (
    SessionFactory,
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.administration import runtime_config
from app.modules.library import trash
from app.modules.printing import (
    dispatch_leases,
    fleet,
    job_import,
    print_spools,
    printer_hub,
    run_reconciliation,
    spool_consumption,
    spool_consumption_admin,
    spool_reservations,
    spoolman_editing,
)
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import MoonrakerProvider
from app.runtime.realtime import InProcessBus
from app.schemas.production_costing import JobCostRates
from tests._statements import StatementLog
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_gcode_artifact,
    build_filament_profile,
    build_print_job,
    build_printer,
    build_user,
)
from tests.fakes.printer_hub import build_hub
from tests.integration.modules.printing._hub_sessions import run_session

REMOTE = "cube.gcode"
SPOOLMAN = "http://spoolman.invalid"
REPLACEMENT_SPOOLMAN = "http://replacement-spoolman.invalid"
NATIVE = "native.invalid"
NON_NATIVE = "plain.invalid"
OTHER_NON_NATIVE = "second-plain.invalid"
OFFLINE = "offline.invalid"
START_TIME = 1_767_225_600.125
NATIVE_GRAMS = 3.0
INITIAL_BALANCE = 500.0


def _frame(state: str, grams_sample_mm: float = 0.0) -> dict[str, Any]:
    active_run = state in {"printing", "complete"}
    return {
        "print_stats": {
            "state": state,
            "filename": REMOTE if active_run else "",
            "run_id": "000001" if active_run else None,
            "run_started_at": START_TIME if active_run else None,
            "filament_used": grams_sample_mm,
        },
        "virtual_sdcard": {"progress": 1.0 if state == "complete" else 0.0},
    }


class _Moonraker(MoonrakerProvider):
    def __init__(
        self,
        base_url: str,
        before_finish: Callable[[], None] | None = None,
        frames: list[dict[str, Any]] | None = None,
        ready_to_finish: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        super().__init__(base_url)
        self.before_finish = before_finish
        self.ready_to_finish = ready_to_finish
        self.frames = frames or [_frame("printing"), _frame("complete", 1000.0)]

    async def query_status(self) -> dict[str, Any]:
        return {"result": {"status": _frame("standby")}}

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        assert stop_event is not None
        await on_status(_frame("standby"))
        for frame in self.frames[:-1]:
            await on_status(frame)
        if self.before_finish is not None:
            self.before_finish()
        if self.ready_to_finish is not None:
            await self.ready_to_finish()
        await on_status(self.frames[-1])
        stop_event.set()


class _SpoolmanWire:
    def __init__(self) -> None:
        self.balances = {1: INITIAL_BALANCE, 2: INITIAL_BALANCE}
        self.decrements: list[tuple[int, float]] = []
        self.destinations: list[str | None] = []
        self.timeout_legacy_setting = False
        self.put_outcome = "confirmed"
        self.before_put: Callable[[], None] | None = None
        self.native_spool_id: int | None = 1
        self.native_connected = True
        self.native_pending: tuple[int, ...] = ()

    def native_debit(self) -> None:
        self.balances[1] -= NATIVE_GRAMS

    def request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host in {"spoolman.invalid", "replacement-spoolman.invalid"}:
            if path == "/api/v1/setting/active_spool":
                if self.timeout_legacy_setting:
                    raise httpx.ReadTimeout(
                        "delayed Spoolman settings", request=request
                    )
                return httpx.Response(404, request=request)
            if request.method == "PUT" and path.endswith("/use"):
                if self.before_put is not None:
                    self.before_put()
                spool_id = int(path.split("/")[-2])
                used_g = float(json.loads(request.content)["use_weight"])
                self.decrements.append((spool_id, used_g))
                self.destinations.append(host)
                self.balances[spool_id] -= used_g
                if self.put_outcome == "timeout":
                    raise httpx.ReadTimeout("response lost after use", request=request)
                if self.put_outcome == "gateway":
                    return httpx.Response(502, request=request)
                if self.put_outcome == "rejected":
                    return httpx.Response(404, request=request)
                if self.put_outcome == "malformed":
                    return httpx.Response(
                        200, text="<html>Proxy</html>", request=request
                    )
                if self.put_outcome == "wrong_spool":
                    return httpx.Response(
                        200, json={"id": spool_id + 1}, request=request
                    )
                return httpx.Response(200, json={"id": spool_id}, request=request)
        if host == OFFLINE:
            raise httpx.ReadTimeout("delayed controller", request=request)
        if host in {NATIVE, NON_NATIVE, OTHER_NON_NATIVE}:
            if path == "/server/info":
                native = ["spoolman"] if host == NATIVE else []
                return httpx.Response(
                    200,
                    json={
                        "result": {
                            "components": ["database", *native],
                            "failed_components": [],
                        }
                    },
                    request=request,
                )
            if path == "/server/database/item":
                return httpx.Response(
                    200,
                    json={
                        "result": {
                            "namespace": "moonraker",
                            "key": "instance_id",
                            "value": ("3" if host == OTHER_NON_NATIVE else "2") * 32,
                        }
                    },
                    request=request,
                )
            if path == "/server/spoolman/status" and host != NATIVE:
                return httpx.Response(404, request=request)
            if path == "/server/spoolman/status" and host == NATIVE:
                return httpx.Response(
                    200,
                    json={
                        "result": {
                            "spoolman_connected": self.native_connected,
                            "spool_id": self.native_spool_id,
                            "pending_reports": [
                                {"spool_id": number, "filament_used": 10.0}
                                for number in self.native_pending
                            ],
                        }
                    },
                    request=request,
                )
        raise AssertionError(
            f"Unexpected protocol request: {request.method} {request.url}"
        )


@pytest.fixture
def spoolman_wire(monkeypatch: pytest.MonkeyPatch) -> _SpoolmanWire:
    wire = _SpoolmanWire()

    def handle_request(
        _transport: httpx.HTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        request.read()
        return wire.request(request)

    async def handle_async_request(
        _transport: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        await request.aread()
        return wire.request(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_request)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request
    )
    return wire


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def concurrent_usage_db(request: pytest.FixtureRequest, tmp_path: Path):
    url = (
        fresh_postgres_database("concurrent_spoolman_usage")
        if request.param == "postgres"
        else f"sqlite:///{tmp_path / 'spool-consumption.sqlite'}"
    )
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    if request.param == "sqlite":
        event.listen(engine, "connect", _set_sqlite_pragmas)
    factory = SQLiteSessionFactory(engine)
    try:
        with factory.session() as session:
            runtime_config.set_spoolman_config(session, base_url=SPOOLMAN)
            runtime_config.set_spoolman_enabled(session, True)
            runtime_config.set_spoolman_write_enabled(session, True)
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def usage_db(threaded_hub_db: None) -> None:
    with get_session_factory().session() as session:
        runtime_config.set_spoolman_config(session, base_url=SPOOLMAN)
        runtime_config.set_spoolman_enabled(session, True)
        runtime_config.set_spoolman_write_enabled(session, True)


def _set_hub_clock(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    """Pin the time a frame is received and the time it is reconciled."""
    monkeypatch.setattr(printer_hub, "utcnow", lambda: now)
    monkeypatch.setattr(run_reconciliation, "utcnow", lambda: now)


def _record_dispatch(
    session: Session,
    host: str,
    spool_id: int | None,
    *,
    verified: bool = True,
) -> tuple[int, int]:
    printer = build_printer(session, name=host, moonraker_url=f"http://{host}")
    artifact = a_gcode_artifact(session, host)
    job = build_print_job(
        session,
        artifact,
        printer=printer,
        state=PrintJobState.STARTED,
        source="vault",
        remote_filename=REMOTE,
        spool_id=spool_id,
    )
    if verified and spool_id is not None:
        started = datetime.fromtimestamp(START_TIME, UTC).replace(tzinfo=None)
        job.start_requested_at = started - timedelta(seconds=1)
        job.start_confirmed_at = started
        actor = build_user(session, superuser=True)
        edit, config = spoolman_editing.read(session)
        target = spoolman_editing.inventory_target(edit, config)
        proof = print_spools.verify_selection_target(session, actor, target)
        assert proof is not None
        print_spools.stage_plan(
            session,
            job,
            print_spools.plan_from_legacy(spool_id, None, None),
            selection_target=proof,
        )
        session.commit()
    assert printer.id is not None and job.id is not None
    return printer.id, job.id


def _stage_start_intent(job_id: int) -> datetime:
    """Supply the admitted command row for tests of incoming printer evidence."""
    requested_at = utcnow().replace(tzinfo=None)
    with get_session_factory().scoped_session() as session:
        job = session.get_one(PrintJob, job_id)
        assert job.state is PrintJobState.UPLOADING
        assert job.start_requested_at is None
        job.start_requested_at = requested_at
        session.commit()
    return requested_at


def _finish(
    printer_id: int,
    job_id: int,
    before_finish: Callable[[], None] | None = None,
    *,
    frames: list[dict[str, Any]] | None = None,
) -> float:
    async def run() -> None:
        hub = build_hub(
            provider_builder=lambda printer: _Moonraker(
                printer.moonraker_url, before_finish, frames
            ),
        )
        await run_session(hub, printer_id)

    asyncio.run(run())
    with get_session_factory().session() as session:
        job = session.get_one(PrintJob, job_id)
        assert job.state is PrintJobState.COMPLETED
        assert job.filament_used_g is not None
        assert job.filament_used_g > 0
        return job.filament_used_g


def _drive_usage(
    printer_id: int,
    frames: list[dict[str, Any]] | None = None,
    *,
    factory: SessionFactory | None = None,
) -> None:
    async def run() -> None:
        hub = PrinterHub(
            InProcessBus(),
            session_factory=factory if factory is not None else get_session_factory(),
            provider_builder=lambda printer: _Moonraker(
                printer.moonraker_url, frames=frames
            ),
        )
        await run_session(hub, printer_id)

    asyncio.run(run())


class TestSpoolConsumption:
    @pytest.mark.parametrize("terminal", ["complete", "idle"])
    def test_terminal_stock_lock_precedes_browse_revision(
        self, usage_db: None, db_session: Session, terminal: str
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NATIVE, 1)
        hub = build_hub()
        hub._sync_active_job_db(
            printer_id, "printing", REMOTE, 0.1, _frame("printing")["print_stats"]
        )
        with StatementLog().recording() as recorded:
            hub._sync_active_job_db(
                printer_id, terminal, REMOTE, 1.0, _frame(terminal)["print_stats"]
            )
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job_id).finished_at is not None
        sql = [" ".join(s.sql.split()) for s in recorded.statements]
        stock = next(
            i
            for i, s in enumerate(sql)
            if s.startswith("SELECT system_config.id FROM system_config")
        )
        terminal_update = next(
            i
            for i, s in enumerate(sql)
            if s.startswith("UPDATE print_jobs SET") and "state=" in s
        )
        assert stock < terminal_update

    @pytest.fixture(autouse=True)
    def live_clock(self, monkeypatch: pytest.MonkeyPatch) -> None:
        present = datetime.now(UTC) - timedelta(seconds=5)
        monkeypatch.setattr(f"{__name__}.START_TIME", present.timestamp())

    def test_native_deduction_tolerates_missing_legacy_setting(
        self, usage_db: None, db_session: Session, spoolman_wire: _SpoolmanWire
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NATIVE, 1)

        _finish(printer_id, job_id, spoolman_wire.native_debit)

        assert spoolman_wire.balances[1] == pytest.approx(
            INITIAL_BALANCE - NATIVE_GRAMS
        )

    def test_ownership_timeout_preserves_spool_balance(
        self, usage_db: None, db_session: Session, spoolman_wire: _SpoolmanWire
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, OFFLINE, 1)
        spoolman_wire.timeout_legacy_setting = True

        _finish(printer_id, job_id)

        assert spoolman_wire.balances[1] == INITIAL_BALANCE

    def test_shared_server_routes_usage_by_physical_controller(
        self, usage_db: None, db_session: Session, spoolman_wire: _SpoolmanWire
    ) -> None:
        native_printer, native_job = _record_dispatch(db_session, NATIVE, 1)
        plain_printer, plain_job = _record_dispatch(db_session, NON_NATIVE, 2)

        _finish(native_printer, native_job, spoolman_wire.native_debit)
        measured_g = _finish(plain_printer, plain_job)

        assert spoolman_wire.decrements == [(2, measured_g)]

    @pytest.mark.parametrize(
        "outcome", ["timeout", "gateway", "malformed", "wrong_spool", "rejected"]
    )
    def test_unconfirmed_reply_is_reconcilable(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
        monkeypatch: pytest.MonkeyPatch,
        outcome: str,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        spoolman_wire.put_outcome = outcome
        grams = _finish(printer_id, job_id)
        receipts = "/api/v1/spoolman/consumption-receipts"

        response = client.get(receipts, headers=auth_headers)
        assert response.status_code == 200, response.text
        [receipt] = response.json()["items"]
        assert receipt["print_job_id"] == job_id
        assert receipt["grams"] == grams
        assert receipt["effect"] == "possible"
        assert receipt["reason"] == ("dispatch_outcome_unknown")
        assert receipt["can_reconcile"] is False
        url = f"{receipts}/{receipt['id']}"
        detail = client.get(url, headers=auth_headers)
        headers = {**auth_headers, "If-Match": detail.headers["ETag"]}
        body = {"resolution": "already_accounted"}
        in_flight = client.post(f"{url}/reconcile", headers=headers, json=body)
        assert in_flight.status_code == 409, in_flight.text

        future = utcnow() + timedelta(minutes=1)
        monkeypatch.setattr(spool_consumption_admin, "utcnow", lambda: future)
        reconciled = client.post(f"{url}/reconcile", headers=headers, json=body)
        assert reconciled.status_code == 200, reconciled.text
        assert reconciled.json()["state"] == "reconciled"
        assert reconciled.json()["effect"] == "possible"
        assert reconciled.json()["resolution"] == "already_accounted"
        assert spoolman_wire.decrements == [(1, grams)]
        assert client.get(receipts, headers=auth_headers).json()["items"] == []

    def test_duplicate_local_registration_cannot_repeat_a_physical_attempt(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        first_printer, first_job = _record_dispatch(db_session, NON_NATIVE, 1)
        second_printer, second_job = _record_dispatch(db_session, NON_NATIVE, 1)

        grams = _finish(first_printer, first_job)
        _finish(second_printer, second_job)

        assert spoolman_wire.decrements == [(1, grams)]
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["reason"] == "attempt_identity_collision"

    def test_completion_cannot_use_an_old_spoolman_configuration(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)

        def change_secret() -> None:
            with get_session_factory().session() as session:
                runtime_config.set_spoolman_config(session, api_key="fixture-new-key")

        _finish(printer_id, job_id, change_secret)

        assert spoolman_wire.decrements == []
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["reason"] == "spool_selection_target_changed"
        assert receipt["target_matches_current"] is False

    def test_native_inspection_does_not_depend_on_writeback_opt_in(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, _ = _record_dispatch(db_session, NATIVE, 1)
        runtime_config.set_spoolman_write_enabled(db_session, False)

        response = client.get(
            f"/api/v1/spoolman/printers/{printer_id}/ownership", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert response.json()["owner"] == "native"
        assert response.json()["reason"] == "native_active"

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/printers/1/ownership"),
            ("GET", "/consumption-receipts"),
            ("GET", "/consumption-receipts/1"),
            ("POST", "/consumption-receipts/1/reconcile"),
        ],
    )
    def test_consumption_admin_entry_points_refuse_ordinary_users(
        self,
        client,
        user_headers,
        method: str,
        path: str,
    ) -> None:
        headers = user_headers("operator")
        response = client.request(
            method,
            f"/api/v1/spoolman{path}",
            headers=headers,
            json={"resolution": "already_accounted"} if method == "POST" else None,
        )
        assert response.status_code == 403, response.text

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/printers/1/ownership"),
            ("GET", "/consumption-receipts"),
            ("GET", "/consumption-receipts/1"),
            ("POST", "/consumption-receipts/1/reconcile"),
        ],
    )
    def test_consumption_admin_entry_points_require_authentication(
        self,
        client,
        method: str,
        path: str,
    ) -> None:
        response = client.request(
            method,
            f"/api/v1/spoolman{path}",
            json={"resolution": "already_accounted"} if method == "POST" else None,
        )
        assert response.status_code == 401, response.text

    def test_sparse_finish_uses_measurement_after_the_history_announcement(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        grams = _finish(
            printer_id,
            job_id,
            frames=[
                {"print_stats": {"state": "printing", "filename": REMOTE}},
                {"print_stats": {"run_id": "000001", "run_started_at": START_TIME}},
                {"print_stats": {"filament_used": 1000.0}},
                {"print_stats": {"state": "complete"}},
            ],
        )
        assert spoolman_wire.decrements == [(1, grams)]

    @pytest.mark.parametrize(
        "contradiction",
        [
            {"filament_used": 1.0},
            {"run_id": None},
            {"print_duration": 1.0},
        ],
        ids=[
            "decreasing-mm",
            "cleared-identity",
            "decreasing-duration",
        ],
    )
    def test_conflicting_live_evidence_prevents_the_charge(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        contradiction: dict[str, Any],
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        _finish(
            printer_id,
            job_id,
            frames=[
                _frame("printing"),
                {"print_stats": {"filament_used": 1000.0, "print_duration": 99.0}},
                {"print_stats": contradiction},
                {"print_stats": {"state": "complete", "filament_used": 1000.0}},
            ],
        )
        assert spoolman_wire.decrements == []

    @pytest.mark.parametrize("announcement", ["immediate", "delayed"])
    def test_same_run_id_with_a_different_start_does_not_close_the_watched_job(
        self, usage_db, db_session, spoolman_wire, announcement: str
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        frames = [_frame("printing", 500)]
        if announcement == "delayed":
            frames.insert(0, {"print_stats": {"state": "printing", "filename": REMOTE}})
        _drive_usage(
            printer_id,
            [
                *frames,
                {"print_stats": {"run_started_at": START_TIME + 1}},
                {"print_stats": {"state": "complete", "filament_used": 1000}},
            ],
        )
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job_id).state is PrintJobState.PRINTING
        external = db_session.exec(
            select(PrintJob).where(
                PrintJob.printer_id == printer_id, PrintJob.source == "external"
            )
        ).one()
        assert external.state is PrintJobState.COMPLETED
        assert spoolman_wire.decrements == []

    def test_concurrent_finishers_send_one_physical_request(
        self,
        concurrent_usage_db: SessionFactory,
        spoolman_wire: _SpoolmanWire,
    ) -> None:
        with concurrent_usage_db.session() as session:
            first, _ = _record_dispatch(session, NON_NATIVE, 1)
            second, _ = _record_dispatch(session, NON_NATIVE, 1)

        async def run() -> None:
            barrier = asyncio.Barrier(2)
            hub = PrinterHub(
                InProcessBus(),
                session_factory=concurrent_usage_db,
                provider_builder=lambda printer: _Moonraker(
                    printer.moonraker_url,
                    ready_to_finish=barrier.wait,
                ),
            )
            async with asyncio.TaskGroup() as sessions:
                sessions.create_task(run_session(hub, first))
                sessions.create_task(run_session(hub, second))

        asyncio.run(run())
        assert len(spoolman_wire.decrements) == 1
        with concurrent_usage_db.session() as session:
            claims = session.exec(select(SpoolConsumptionReceipt)).all()
            assert sorted(receipt.reason.value for receipt in claims) == [
                "applied",
                "attempt_identity_collision",
            ]

    def test_direct_status_callback_cannot_authorize_write(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        hub,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)

        async def run() -> None:
            provider = _Moonraker(f"http://{NON_NATIVE}")
            for frame in [
                _frame("standby"),
                _frame("printing"),
                _frame("complete", 1000.0),
            ]:
                await hub._handle_status(printer_id, frame, client=provider)

        asyncio.run(run())

        db_session.refresh(db_session.get_one(PrintJob, job_id))
        assert db_session.get_one(PrintJob, job_id).state is PrintJobState.COMPLETED
        assert spoolman_wire.decrements == []

    def test_legacy_force_remains_inert_during_native_tracking(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NATIVE, 1)
        runtime_config.set_spoolman_write_force(db_session, True)

        _finish(printer_id, job_id, spoolman_wire.native_debit)

        assert spoolman_wire.decrements == []

    def test_history_finish_keeps_the_observation_for_review(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        started = datetime.fromtimestamp(START_TIME, UTC)

        def import_run() -> None:
            with get_session_factory().session() as session:
                job_import.import_runs(
                    session,
                    printer_id=printer_id,
                    runs=[
                        ProviderRun(
                            filename=REMOTE,
                            started_at=started,
                            outcome=RunOutcome.COMPLETED,
                            status="completed",
                            run_id="000001",
                            finished_at=started + timedelta(seconds=90),
                            filament_used_mm=1000.0,
                        )
                    ],
                )

        _finish(printer_id, job_id, import_run)
        import_run()

        assert spoolman_wire.decrements == []
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["print_job_id"] == job_id
        assert receipt["reason"] == "attempt_unverified"

    def test_disabled_integration_skips_completion_probe(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        runtime_config.set_spoolman_enabled(db_session, False)
        requests = []
        original = spoolman_wire.request

        def record_request(request: httpx.Request) -> httpx.Response:
            requests.append(request.url)
            return original(request)

        spoolman_wire.request = record_request
        _finish(printer_id, job_id)

        assert requests == []
        assert (
            client.get(
                "/api/v1/spoolman/consumption-receipts?status=all", headers=auth_headers
            ).json()["items"]
            == []
        )

    def test_reconcile_requires_current_receipt_etag(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, OFFLINE, 1)
        _finish(printer_id, job_id)
        receipts = "/api/v1/spoolman/consumption-receipts"
        [receipt] = client.get(receipts, headers=auth_headers).json()["items"]
        url = f"{receipts}/{receipt['id']}"
        detail = client.get(url, headers=auth_headers)
        body = {"resolution": "no_adjustment_needed"}

        missing = client.post(f"{url}/reconcile", headers=auth_headers, json=body)
        assert missing.status_code == 428, missing.text
        headers = {**auth_headers, "If-Match": detail.headers["ETag"]}
        updated = client.post(f"{url}/reconcile", headers=headers, json=body)
        assert updated.status_code == 200, updated.text
        stale = client.post(f"{url}/reconcile", headers=headers, json=body)
        assert stale.status_code == 412, stale.text

    def test_reconciled_receipt_invalidates_prior_stock_reads(
        self, usage_db, db_session, spoolman_wire, client, auth_headers
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NATIVE, 1)
        _finish(printer_id, job_id, spoolman_wire.native_debit)
        factory = get_session_factory()
        with factory.session() as session:
            receipt = session.exec(select(SpoolConsumptionReceipt)).one()
            key = (receipt.spool_selection_target, receipt.spool_id)
            before = session.get_one(SpoolReservationFence, key).invalidated
            receipt_id = receipt.id
        url = f"/api/v1/spoolman/consumption-receipts/{receipt_id}"
        detail = client.get(url, headers=auth_headers)
        updated = client.post(
            f"{url}/reconcile",
            headers={**auth_headers, "If-Match": detail.headers["ETag"]},
            json={"resolution": "already_accounted"},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["state"] == "reconciled"
        with factory.session() as session:
            assert session.get_one(SpoolReservationFence, key).invalidated > before
        assert spoolman_wire.decrements == []

    def test_receipt_cursor_retains_filter_scope(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        first_printer, first_job = _record_dispatch(db_session, OFFLINE, 1)
        last_printer, last_job = _record_dispatch(db_session, OFFLINE, 1)
        _finish(first_printer, first_job)
        _finish(last_printer, last_job)
        url = "/api/v1/spoolman/consumption-receipts"

        first = client.get(url, headers=auth_headers, params={"limit": 1})
        assert first.status_code == 200, first.text
        assert first.json()["items"][0]["print_job_id"] == last_job
        cursor = first.json()["next_cursor"]
        second = client.get(
            url, headers=auth_headers, params={"limit": 1, "cursor": cursor}
        )
        assert second.json()["items"][0]["print_job_id"] == first_job
        assert second.json()["next_cursor"] is None
        wrong = client.get(
            url,
            headers=auth_headers,
            params={"limit": 1, "cursor": cursor, "printer_id": first_printer},
        )
        assert wrong.status_code == 422, wrong.text

    def test_equal_attempt_metadata_on_independent_controllers_can_both_write(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        first, first_job = _record_dispatch(db_session, NON_NATIVE, 1)
        second, second_job = _record_dispatch(db_session, OTHER_NON_NATIVE, 2)

        first_grams = _finish(first, first_job)
        second_grams = _finish(second, second_job)

        assert spoolman_wire.decrements == [(1, first_grams), (2, second_grams)]

    def test_ownership_inspection_rechecks_revoked_authority(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer_id, _ = _record_dispatch(db_session, NATIVE, 1)
        admin = db_session.exec(
            select(User).where(User.username == "test-writer")
        ).one()
        admin_id = admin.id
        original = spoolman_wire.request

        def revoke_on_request(request: httpx.Request) -> httpx.Response:
            with get_session_factory().session() as session:
                actor = session.get_one(User, admin_id)
                actor.is_superuser = False
                session.commit()
            return original(request)

        monkeypatch.setattr(spoolman_wire, "request", revoke_on_request)
        response = client.get(
            f"/api/v1/spoolman/printers/{printer_id}/ownership", headers=auth_headers
        )

        assert response.status_code == 403, response.text

    @pytest.mark.parametrize("changes", ["destination", "roundtrip", "credentials"])
    def test_spool_selected_before_target_changes_cannot_decrement(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        changes: str,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        if changes in {"destination", "roundtrip"}:
            runtime_config.set_spoolman_config(
                db_session, base_url=REPLACEMENT_SPOOLMAN
            )
        if changes == "roundtrip":
            runtime_config.set_spoolman_config(db_session, base_url=SPOOLMAN)
        if changes == "credentials":
            runtime_config.set_spoolman_config(db_session, api_key="fixture-new-key")

        _finish(printer_id, job_id)

        assert spoolman_wire.decrements == []
        assert spoolman_wire.balances[1] == INITIAL_BALANCE

    def test_legacy_unbound_selection_is_held_without_a_probe(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1, verified=False)

        _finish(printer_id, job_id)

        assert spoolman_wire.decrements == []
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["reason"] == "spool_selection_unverified"
        assert receipt["target_matches_current"] is False

    def test_same_target_can_opt_in_after_plan_acceptance(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        runtime_config.set_spoolman_write_enabled(db_session, False)
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        runtime_config.set_spoolman_write_enabled(db_session, True)

        weight = _finish(printer_id, job_id)

        assert spoolman_wire.decrements == [(1, weight)]

    def test_unchanged_credential_does_not_invalidate_selection(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        runtime_config.set_spoolman_config(db_session, api_key="fixture-key")
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        runtime_config.set_spoolman_config(db_session, api_key="fixture-key")

        weight = _finish(printer_id, job_id)

        assert spoolman_wire.decrements == [(1, weight)]

    def test_restore_epoch_invalidates_queued_spool_selection(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        revision = db_session.get_one(LibraryRevision, 1)
        revision.epoch = uuid4().hex
        db_session.commit()

        _finish(printer_id, job_id)

        assert spoolman_wire.decrements == []
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["reason"] == "spool_selection_target_changed"

    def test_stale_explicit_selection_is_refused_when_queueing(
        self,
        usage_db,
        db_session,
        client,
        auth_headers,
    ) -> None:
        edit, config = spoolman_editing.read(db_session)
        target = spoolman_editing.inventory_target(edit, config)
        runtime_config.set_spoolman_config(db_session, base_url=REPLACEMENT_SPOOLMAN)
        artifact = a_gcode_artifact(db_session, "Fixture queue")
        printer = build_printer(db_session)

        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "printer_id": printer.id,
                "strategy": "manual",
                "spool_id": 1,
                "spool_selection_target": target,
            },
        )

        assert queued.status_code == 412, queued.text
        assert queued.json()["detail"] == "spool_selection_target_changed"

    @pytest.mark.parametrize(
        "claimed", [False, True], ids=["before-claim", "after-claim"]
    )
    def test_interrupted_completion_never_replays_the_physical_attempt(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
        monkeypatch: pytest.MonkeyPatch,
        claimed: bool,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        claim = spool_consumption._claim

        def stop_in_finish(factory, completion, observation):
            if claimed:
                assert claim(factory, completion, observation) is not None
            raise RuntimeError("interrupted finish")

        with monkeypatch.context() as patch:
            patch.setattr(spool_consumption, "_claim", stop_in_finish)
            _finish(printer_id, job_id)

        assert spoolman_wire.decrements == []
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["reason"] == (
            "dispatch_outcome_unknown" if claimed else "interrupted_before_dispatch"
        )
        assert receipt["can_reconcile"] is False
        _finish(printer_id, job_id, frames=[_frame("complete", 1000.0)])
        assert spoolman_wire.decrements == []

    def test_no_selected_spool_leaves_no_consumption_receipt(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, None)

        with get_session_factory().session() as session:
            engine = session.get_bind()
        stock_queries = []

        def capture(_conn, _cursor, statement, _params, _context, _executemany):
            if "spool_reservation_" in statement.lower():
                stock_queries.append(statement)

        event.listen(engine, "before_cursor_execute", capture)
        try:
            _finish(printer_id, job_id)
        finally:
            event.remove(engine, "before_cursor_execute", capture)

        assert stock_queries == []

        assert spoolman_wire.decrements == []
        assert (
            client.get(
                "/api/v1/spoolman/consumption-receipts?status=all", headers=auth_headers
            ).json()["items"]
            == []
        )

    def test_completion_receipt_failure_rolls_back_the_finished_job(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        stage_completion = spool_consumption.stage_completion

        def fail_after_staging(*args, **kwargs):
            stage_completion(*args, **kwargs)
            raise RuntimeError("completion transaction interrupted")

        monkeypatch.setattr(spool_consumption, "stage_completion", fail_after_staging)

        async def run() -> None:
            hub = build_hub(
                provider_builder=lambda printer: _Moonraker(printer.moonraker_url)
            )
            await run_session(hub, printer_id)

        asyncio.run(run())

        with get_session_factory().session() as session:
            assert session.get_one(PrintJob, job_id).state is PrintJobState.PRINTING
            receipt = session.exec(select(SpoolConsumptionReceipt)).one()
            assert receipt.state.value == "observing"
            assert receipt.finished_at is None
        assert spoolman_wire.decrements == []

    def test_purge_keeps_the_finalized_physical_claim(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        grams = _finish(printer_id, job_id)

        with get_session_factory().session() as session:
            job = session.get_one(PrintJob, job_id)
            file = session.get_one(File, job.file_id)
            file.deleted_at = utcnow().replace(tzinfo=None)
            session.flush()
            trash.hard_delete_file(
                session,
                file,
                ownership_preflighted=True,
                prepared_deletions=[],
            )
            session.commit()
            receipt = session.exec(select(SpoolConsumptionReceipt)).one()
            assert receipt.print_job_ref is None
            assert receipt.print_job_id == job_id
            assert receipt.physical_key is not None
            attempt = session.exec(select(SpoolReservationAttempt)).one()
            production = session.exec(select(ProductionAttempt)).one()
            assert attempt.job_id is None
            assert attempt.production_attempt_id == production.id
            assert attempt.receipt_id == receipt.id

        duplicate_printer, duplicate_job = _record_dispatch(db_session, NON_NATIVE, 1)
        _finish(duplicate_printer, duplicate_job)
        assert spoolman_wire.decrements == [(1, grams)]

    @pytest.mark.parametrize(
        ("connected", "active", "pending", "reason"),
        [
            (True, None, (1,), "native_target_unverified"),
            (True, None, (), "native_inactive"),
            (False, None, (), "native_offline"),
            (True, 2, (), "spool_mismatch"),
        ],
        ids=["pending", "inactive", "disconnected", "mismatched-spool"],
    )
    def test_native_observation_explains_why_printstash_did_not_send(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
        connected: bool,
        active: int | None,
        pending: tuple[int, ...],
        reason: str,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NATIVE, 1)
        spoolman_wire.native_connected = connected
        spoolman_wire.native_spool_id = active
        spoolman_wire.native_pending = pending

        _finish(printer_id, job_id)

        assert spoolman_wire.decrements == []
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["reason"] == reason

    @pytest.mark.parametrize(
        "sample", [0.0, False, None], ids=["zero", "boolean", "missing"]
    )
    def test_no_valid_measurement_leaves_no_consumption_receipt(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
        sample,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        final = _frame("complete")
        final["print_stats"]["filament_used"] = sample

        async def run() -> None:
            hub = build_hub(
                provider_builder=lambda printer: _Moonraker(
                    printer.moonraker_url,
                    frames=[_frame("printing"), final],
                ),
            )
            await run_session(hub, printer_id)

        asyncio.run(run())

        with get_session_factory().session() as session:
            assert session.get_one(PrintJob, job_id).state is PrintJobState.COMPLETED
        page = client.get(
            "/api/v1/spoolman/consumption-receipts?status=all", headers=auth_headers
        )
        assert page.json()["items"] == []
        assert spoolman_wire.decrements == []

    def test_writeback_off_keeps_the_selected_spool_undebited(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        runtime_config.set_spoolman_write_enabled(db_session, False)
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)

        _finish(printer_id, job_id)

        assert spoolman_wire.decrements == []
        with get_session_factory().session() as session:
            assert session.exec(select(SpoolConsumptionReceipt)).all() == []

    def test_multi_spool_measurement_is_never_charged_to_one_spool(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, None)
        job = db_session.get_one(PrintJob, job_id)
        started = datetime.fromtimestamp(START_TIME, UTC).replace(tzinfo=None)
        job.start_requested_at = started - timedelta(seconds=1)
        job.start_confirmed_at = started
        actor = build_user(db_session, superuser=True)
        edit, config = spoolman_editing.read(db_session)
        target = spoolman_editing.inventory_target(edit, config)
        proof = print_spools.verify_selection_target(db_session, actor, target)
        assert proof is not None
        print_spools.stage_plan(
            db_session,
            job,
            [
                print_spools.PlannedSpool(0, print_spools.SpoolSnapshot(1, None, None)),
                print_spools.PlannedSpool(1, print_spools.SpoolSnapshot(2, None, None)),
            ],
            selection_target=proof,
        )
        db_session.commit()

        _finish(printer_id, job_id)

        assert job.spool_selection_target == target
        assert job.spool_id is None
        assert spoolman_wire.decrements == []
        with get_session_factory().session() as session:
            attempt = session.exec(select(SpoolReservationAttempt)).one()
            assert attempt.job_id == job_id
            assert set(attempt.demands_g) == {"1", "2"}
            assert attempt.receipt_id is None

    def test_purge_removes_an_unfinished_observation(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        """A running print keeps its receipt; once the printer has lost it, a purge takes both."""
        refused: list[PrintJobState] = []
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)

        def purge_during_print() -> None:
            with get_session_factory().session() as session:
                assert (
                    session.exec(select(SpoolConsumptionReceipt)).one().state.value
                    == "observing"
                )
                job = session.get_one(PrintJob, job_id)
                file = session.get_one(File, job.file_id)
                file.deleted_at = utcnow().replace(tzinfo=None)
                session.flush()
                state = job.state
                try:
                    trash.hard_delete_file(
                        session,
                        file,
                        ownership_preflighted=True,
                        prepared_deletions=[],
                    )
                except trash.StockPurgeConflictError:
                    refused.append(state)
                    raise
                session.commit()

        async def run() -> None:
            hub = build_hub(
                provider_builder=lambda printer: _Moonraker(
                    printer.moonraker_url,
                    before_finish=purge_during_print,
                ),
            )
            await run_session(hub, printer_id, connections=2)

        asyncio.run(run())

        assert refused == [PrintJobState.PRINTING]
        with get_session_factory().session() as session:
            assert session.exec(select(SpoolConsumptionReceipt)).all() == []
        assert spoolman_wire.decrements == []

    def test_initial_standby_does_not_prove_a_live_start(
        self, usage_db, db_session, spoolman_wire
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)

        class AlreadyPrinting(_Moonraker):
            async def subscribe_status(self, on_status, *, stop_event=None):
                assert stop_event is not None
                await on_status(_frame("printing"))
                await on_status(_frame("complete", 1000.0))
                stop_event.set()

        async def run() -> None:
            hub = build_hub(
                provider_builder=lambda printer: AlreadyPrinting(printer.moonraker_url)
            )
            await run_session(hub, printer_id)

        asyncio.run(run())
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job_id).state is PrintJobState.COMPLETED
        assert spoolman_wire.decrements == []

    def test_reconnect_during_a_print_withdraws_start_evidence(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        connections = 0

        class DisconnectingProvider(_Moonraker):
            async def query_status(self) -> dict[str, Any]:
                state = "printing" if connections else "standby"
                return {"result": {"status": _frame(state)}}

            async def subscribe_status(self, on_status, *, stop_event=None):
                nonlocal connections
                connections += 1
                if connections == 1:
                    await on_status(_frame("standby"))
                    await on_status(_frame("printing"))
                else:
                    await on_status(_frame("printing", 500.0))
                    await on_status(_frame("complete", 1000.0))
                    assert stop_event is not None
                    stop_event.set()

        async def run() -> None:
            hub = build_hub(
                provider_builder=lambda printer: DisconnectingProvider(
                    printer.moonraker_url
                ),
            )
            await run_session(hub, printer_id, connections=2)

        asyncio.run(run())

        assert connections == 2
        assert spoolman_wire.decrements == []
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["print_job_id"] == job_id
        assert receipt["reason"] == "attempt_unverified"

    @pytest.mark.parametrize(
        ("late_evidence", "reason"),
        [
            ("measured_weight", "attempt_unverified"),
            ("native_selected_spool", "native_target_unverified"),
            ("native_other_spool", "spool_mismatch"),
        ],
    )
    def test_claim_rechecks_the_completed_job_against_late_evidence(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
        monkeypatch: pytest.MonkeyPatch,
        late_evidence: str,
        reason: str,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        claim = spool_consumption._claim

        def update_history(factory, completion, observation):
            with factory.session() as session:
                if late_evidence == "measured_weight":
                    session.get_one(PrintJob, job_id).filament_used_g = 9.0
                else:
                    spool = 1 if late_evidence == "native_selected_spool" else 2
                    report = print_spools.ReportedSpool(
                        "spoolman", print_spools.SpoolSnapshot(spool, None, None)
                    )
                    print_spools.stage_reports(session, {job_id: [report]})
                session.commit()
            return claim(factory, completion, observation)

        monkeypatch.setattr(spool_consumption, "_claim", update_history)

        _finish(printer_id, job_id)

        assert spoolman_wire.decrements == []
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["reason"] == reason

    def test_reused_run_id_with_a_new_start_can_record_a_new_charge(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        first_printer, first_job = _record_dispatch(db_session, NON_NATIVE, 1)
        second_printer, second_job = _record_dispatch(db_session, NON_NATIVE, 1)
        first = _finish(first_printer, first_job)
        frames = [_frame("printing"), _frame("complete", 1000.0)]
        for frame in frames:
            frame["print_stats"]["run_started_at"] = START_TIME + 3

        second = _finish(second_printer, second_job, frames=frames)

        assert spoolman_wire.decrements == [(1, first), (1, second)]

    @pytest.mark.parametrize("old_mm", [5000.0, 100.0])
    def test_sparse_new_run_never_keeps_the_previous_measurements(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        old_mm: float,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        job.production_rates = JobCostRates(
            currency="USD",
            machine_per_hour=12,
            material_per_kg=None,
            slicer_seconds=3600,
            slicer_grams=20,
        ).model_dump()
        db_session.commit()
        start = _frame("printing")
        start["print_stats"].pop("filament_used")

        def check_new_active_run() -> None:
            with get_session_factory().session() as session:
                active = session.get_one(PrintJob, job_id)
                assert active.filament_used_mm is None
                assert active.actual_duration_s is None

        grams = _finish(
            printer_id,
            job_id,
            check_new_active_run,
            frames=[
                {
                    "print_stats": {
                        "state": "standby",
                        "filament_used": old_mm,
                        "total_duration": 500,
                    }
                },
                start,
                {
                    "print_stats": {
                        "state": "complete",
                        "filament_used": 1000.0,
                        "print_duration": 75,
                    }
                },
            ],
        )

        db_session.refresh(job)
        assert job.filament_used_mm == 1000.0
        assert job.actual_duration_s == 75
        assert spoolman_wire.decrements == [(1, grams)]

    def test_matching_history_supplies_measurement_to_a_completed_live_receipt(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        start = _frame("printing")
        start["print_stats"].pop("filament_used")
        _drive_usage(printer_id, [start, {"print_stats": {"state": "complete"}}])
        with get_session_factory().session() as session:
            live = session.get_one(PrintJob, job_id)
            assert live.state is PrintJobState.COMPLETED
            assert not live.filament_used_mm
        started = datetime.fromtimestamp(START_TIME, UTC)
        report = ProviderRun(
            filename=REMOTE,
            started_at=started,
            run_id="000001",
            outcome=RunOutcome.COMPLETED,
            status="completed",
            finished_at=started + timedelta(seconds=90),
            filament_used_mm=1000.0,
        )
        for _ in range(2):
            with get_session_factory().session() as session:
                job_import.import_runs(session, printer_id=printer_id, runs=[report])

        response = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        )
        [held] = response.json()["items"]
        assert held["print_job_id"] == job_id
        assert held["effect"] == "none"
        assert held["grams"] == pytest.approx(2.98)
        assert spoolman_wire.decrements == []

    @pytest.mark.parametrize("review_first", [False, True])
    def test_terminal_accounting_serializes_exact_late_history(
        self, concurrent_usage_db, spoolman_wire, review_first: bool
    ) -> None:
        factory = concurrent_usage_db
        with factory.session() as session:
            printer_id, job_id = _record_dispatch(session, NON_NATIVE, 1)
            job = session.get_one(PrintJob, job_id)
            assert job.spool_selection_target is not None
            session.add(
                SpoolReservationAttempt(
                    job_id=None,
                    printer_id=None,
                    plate_index=None,
                    selection_target=job.spool_selection_target,
                    demands_g={"1": "1"},
                    state=StockAttemptState.SETTLED,
                )
            )
            user = build_user(session, superuser=True)
            assert user.id is not None
            actor = spool_reservations.StockActor(user.id, user.auth_version)
            session.commit()
        start = _frame("printing")
        start["print_stats"].pop("filament_used")
        _drive_usage(
            printer_id, [start, {"print_stats": {"state": "complete"}}], factory=factory
        )
        with factory.session() as session:
            [item] = spool_reservations.read_accounting(session, actor)
            production = session.exec(select(ProductionAttempt)).one()
            assert item.production_attempt_id == production.id
            assert item.attempt_id != production.id
            assert item.receipt_id is None

        def review(version: int) -> None:
            with factory.session() as session:
                spool_reservations.stage_accounting_review(
                    session,
                    actor,
                    item.attempt_id,
                    expected_version=version,
                    resolutions={1: SpoolConsumptionResolution.ALREADY_ACCOUNTED},
                )
                session.commit()

        if review_first:
            review(item.version)
        started = datetime.fromtimestamp(START_TIME, UTC)
        with factory.session() as session:
            job_import.import_runs(
                session,
                printer_id=printer_id,
                runs=[
                    ProviderRun(
                        filename=REMOTE,
                        started_at=started,
                        run_id="000001",
                        outcome=RunOutcome.COMPLETED,
                        status="completed",
                        finished_at=started + timedelta(seconds=90),
                        filament_used_mm=1000.0,
                    )
                ],
            )
        with factory.session() as session:
            saved = session.get_one(PrintJob, job_id)
            assert saved.filament_used_g == pytest.approx(2.98)
            if review_first:
                assert not spool_reservations.read_accounting(session, actor)
                assert session.exec(select(SpoolConsumptionReceipt)).first() is None
            else:
                [pending] = spool_reservations.read_accounting(session, actor)
                latest_version = pending.version
                receipt = session.exec(select(SpoolConsumptionReceipt)).one()
                assert pending.receipt_id == receipt.id
                assert pending.production_attempt_id == production.id
        if not review_first:
            with pytest.raises(OperationError, match="edit_conflict"):
                review(item.version)
            with pytest.raises(OperationError, match="stock_accounting_not_reviewable"):
                review(latest_version)
        assert spoolman_wire.decrements == []

    def test_usage_claim_fences_stock_before_sending(
        self, usage_db, db_session, spoolman_wire
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        factory = get_session_factory()

        def during_send() -> None:
            with factory.session() as session:
                receipt = session.exec(select(SpoolConsumptionReceipt)).one()
                assert receipt.dispatch_started_at is not None
                fence = session.get_one(
                    SpoolReservationFence,
                    (receipt.spool_selection_target, receipt.spool_id),
                )
                assert fence.invalidated >= 2

        spoolman_wire.before_put = during_send
        grams = _finish(printer_id, job_id)
        assert spoolman_wire.decrements == [(1, grams)]

    def test_applied_receipt_invalidates_pre_result_observation(
        self, usage_db, db_session, spoolman_wire
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        factory = get_session_factory()
        before_result = []

        def during_send() -> None:
            with factory.session() as session:
                before_result.append(
                    session.exec(select(SpoolReservationFence)).one().invalidated
                )

        spoolman_wire.before_put = during_send
        _finish(printer_id, job_id)
        with factory.session() as session:
            receipt = session.exec(select(SpoolConsumptionReceipt)).one()
            attempt = session.exec(select(SpoolReservationAttempt)).one()
            assert receipt.state is SpoolConsumptionState.APPLIED
            assert attempt.receipt_id == receipt.id
            assert receipt.spool_selection_target is not None
            fence = session.get_one(
                SpoolReservationFence,
                (receipt.spool_selection_target, receipt.spool_id),
            )
            [before] = before_result
            assert fence.invalidated > before

    def test_retry_history_keeps_the_retired_terminal_commitment(
        self, usage_db, db_session, spoolman_wire
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        owner = build_user(db_session, superuser=True)
        assert owner.id is not None
        owner_id = owner.id
        job = db_session.get_one(PrintJob, job_id)
        assert job.start_requested_at is not None
        job.dispatch_claimed_at = job.start_requested_at
        db_session.commit()

        failed = _frame("complete", 1000.0)
        failed["print_stats"]["state"] = "error"
        _drive_usage(printer_id, [_frame("printing", 500.0), failed])
        factory = get_session_factory()
        with factory.session() as session:
            original = session.exec(select(SpoolReservationAttempt)).one()
            original_id = original.id
            fleet.retry_queue_job(session, job_id, session.get_one(User, owner_id))

        started = datetime.fromtimestamp(START_TIME, UTC)
        with factory.session() as session:
            [run] = job_import.import_runs(
                session,
                printer_id=printer_id,
                runs=[
                    ProviderRun(
                        filename=REMOTE,
                        started_at=started,
                        run_id="000001",
                        outcome=RunOutcome.FAILED,
                        status="failed",
                        finished_at=started + timedelta(seconds=90),
                        print_duration_s=75,
                    )
                ],
            )
            assert run.updated
            [attempt] = session.exec(select(SpoolReservationAttempt)).all()
            [production] = session.exec(select(ProductionAttempt)).all()
            assert attempt.id == original_id
            assert attempt.production_attempt_id == production.id
            assert not production.is_current
            assert production.actual_duration_s == 75
            assert session.get_one(PrintJob, job_id).state is PrintJobState.QUEUED
        assert spoolman_wire.decrements == []

    @pytest.mark.parametrize("command", ["upload-only", "pre-ack-start", "no-ack"])
    def test_pending_upload_matches_live_status_only_after_start_is_admitted(
        self, usage_db, db_session, spoolman_wire, client, auth_headers, command: str
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        job.state = PrintJobState.UPLOADING
        job.start_requested_at = None
        job.start_confirmed_at = None
        assert dispatch_leases.acquire(db_session, printer_id, job_id)
        db_session.commit()
        if command == "upload-only":
            _drive_usage(printer_id)
        else:
            requested_at = _stage_start_intent(job_id)
            active, complete = _frame("printing", 100), _frame("complete", 1000)
            provider_started = datetime.now(UTC).timestamp()
            for frame in (active, complete):
                frame["print_stats"]["run_started_at"] = provider_started

            def acknowledge() -> None:
                with get_session_factory().scoped_session() as session:
                    assert (
                        session.get_one(PrintJob, job_id).state
                        is PrintJobState.PRINTING
                    )
                    if command == "pre-ack-start":
                        assert dispatch_leases.confirm_start(
                            session, job_id, requested_at
                        )
                        session.commit()

            _finish(printer_id, job_id, acknowledge, frames=[active, complete])

        db_session.refresh(job)
        if command == "pre-ack-start":
            assert job.state is PrintJobState.COMPLETED
            assert spoolman_wire.decrements == [(1, job.filament_used_g)]
        else:
            assert job.state is (
                PrintJobState.UPLOADING
                if command == "upload-only"
                else PrintJobState.COMPLETED
            )
            assert job.start_confirmed_at is None
            assert spoolman_wire.decrements == []
        if command == "no-ack":
            [receipt] = client.get(
                "/api/v1/spoolman/consumption-receipts", headers=auth_headers
            ).json()["items"]
            assert receipt["print_job_id"] == job_id
            assert receipt["reason"] == "attempt_unverified"
            assert receipt["effect"] == "none"
            assert receipt["grams"] == pytest.approx(2.98)

    def test_acknowledgement_of_an_old_request_cannot_promote_a_retried_upload(
        self, usage_db, db_session
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        job.state = PrintJobState.UPLOADING
        job.start_requested_at = None
        job.start_confirmed_at = None
        assert dispatch_leases.acquire(db_session, printer_id, job_id)
        db_session.commit()
        old_request = _stage_start_intent(job_id)
        with get_session_factory().scoped_session() as session:
            assert dispatch_leases.fail(
                session,
                dispatch_leases.DispatchAttempt.of(job),
                "printer_not_ready",
                definitely_not_started=True,
            )
            session.commit()
        db_session.refresh(job)
        job.state = PrintJobState.UPLOADING
        job.finished_at = None
        job.start_requested_at = None
        job.start_confirmed_at = None
        assert dispatch_leases.acquire(db_session, printer_id, job_id)
        db_session.commit()
        current_request = _stage_start_intent(job_id)
        with get_session_factory().scoped_session() as session:
            assert not dispatch_leases.confirm_start(session, job_id, old_request)
            after_late_ack = session.get_one(PrintJob, job_id)
            assert after_late_ack.state is PrintJobState.UPLOADING
            assert after_late_ack.start_confirmed_at is None
            assert dispatch_leases.confirm_start(session, job_id, current_request)
            session.commit()
        db_session.refresh(job)
        assert job.state is PrintJobState.STARTED
        assert job.start_requested_at == current_request
        assert job.start_confirmed_at is not None

    def test_confirmed_unidentified_run_preserves_review(
        self, usage_db, db_session, spoolman_wire, client, auth_headers, monkeypatch
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        active, complete = _frame("printing", 100), _frame("complete", 1000)
        for frame in (active, complete):
            frame["print_stats"].pop("run_id")
            frame["print_stats"].pop("run_started_at")

        def advance_clock() -> None:
            current_time = utcnow() + timedelta(minutes=10)
            _set_hub_clock(monkeypatch, current_time)

        assert _finish(printer_id, job_id, advance_clock, frames=[active, complete]) > 0

        assert spoolman_wire.decrements == []
        db_session.expire_all()
        job = db_session.get_one(PrintJob, job_id)
        assert job.state is PrintJobState.COMPLETED
        assert job.provider_job_id is None
        response = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        )
        [receipt] = response.json()["items"]
        assert receipt["print_job_id"] == job_id
        assert receipt["grams"] == pytest.approx(2.98)
        assert receipt["reason"] == "attempt_unverified"

    @pytest.mark.parametrize(
        ("terminal", "outcome"),
        [
            ("complete", PrintJobState.COMPLETED),
            ("cancelled", PrintJobState.CANCELLED),
            ("error", PrintJobState.FAILED),
        ],
    )
    def test_selected_job_without_history_updates_through_pause_after_ten_minutes(
        self, usage_db, db_session, spoolman_wire, monkeypatch, terminal, outcome
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)

        states = []

        class StatusWithoutHistory(_Moonraker):
            async def subscribe_status(self, on_status, *, stop_event=None) -> None:
                assert stop_event is not None
                await on_status(_frame("standby"))
                await on_status(
                    {
                        "print_stats": {
                            "state": "printing",
                            "filename": REMOTE,
                            "filament_used": 20,
                        }
                    }
                )
                future = utcnow() + timedelta(minutes=10)
                _set_hub_clock(monkeypatch, future)
                for state in ("printing", "paused", "printing", terminal):
                    await on_status(
                        {"print_stats": {"state": state, "filament_used": 1000}}
                    )
                    with get_session_factory().session() as session:
                        states.append(session.get_one(PrintJob, job_id).state)
                stop_event.set()

        async def run() -> None:
            hub = build_hub(
                provider_builder=lambda printer: StatusWithoutHistory(
                    printer.moonraker_url
                )
            )
            await run_session(hub, printer_id)

        asyncio.run(run())
        assert states == [
            PrintJobState.PRINTING,
            PrintJobState.PAUSED,
            PrintJobState.PRINTING,
            outcome,
        ]
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job_id).state is outcome
        assert (
            db_session.exec(
                select(PrintJob).where(
                    PrintJob.printer_id == printer_id, PrintJob.source == "external"
                )
            ).all()
            == []
        )
        assert spoolman_wire.decrements == []

    def test_delayed_history_with_predating_start_breaks_provisional_match(
        self, usage_db, db_session, spoolman_wire
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        job.production_rates = JobCostRates(
            currency="USD",
            machine_per_hour=12,
            material_per_kg=None,
            slicer_seconds=3600,
            slicer_grams=20,
        ).model_dump()
        db_session.commit()
        _drive_usage(
            printer_id,
            [
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": REMOTE,
                        "filament_used": 333,
                        "total_duration": 30,
                    }
                },
                {"print_stats": {"run_id": "000001", "run_started_at": START_TIME - 2}},
                {"print_stats": {"state": "complete", "filament_used": 1000}},
            ],
        )
        db_session.expire_all()
        provisional = db_session.get_one(PrintJob, job_id)
        assert provisional.state is PrintJobState.STARTED
        assert provisional.started_at == provisional.start_confirmed_at
        assert provisional.progress == 0
        assert provisional.filament_used_mm is None
        assert provisional.actual_duration_s is None
        assert provisional.provider_job_id is None
        external = db_session.exec(
            select(PrintJob).where(
                PrintJob.printer_id == printer_id, PrintJob.source == "external"
            )
        ).one()
        assert external.state is PrintJobState.COMPLETED
        assert external.spool_id is None
        assert spoolman_wire.decrements == []

    def test_unidentified_pre_ack_status_does_not_replace_the_upload_outcome(
        self, usage_db, db_session, spoolman_wire
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        job.state = PrintJobState.UPLOADING
        job.start_requested_at = None
        job.start_confirmed_at = None
        assert dispatch_leases.acquire(db_session, printer_id, job_id)
        db_session.commit()
        _stage_start_intent(job_id)

        _drive_usage(
            printer_id, [{"print_stats": {"state": "printing", "filename": REMOTE}}]
        )

        with get_session_factory().scoped_session() as session:
            assert dispatch_leases.fail(
                session, dispatch_leases.DispatchAttempt.of(job), "printer_not_ready"
            )
            session.commit()
        db_session.refresh(job)
        assert job.state is PrintJobState.FAILED
        assert job.start_confirmed_at is None
        assert spoolman_wire.decrements == []

    @pytest.mark.parametrize(
        "reconnect",
        ["recent", "unidentified", "exact", "wrong-start", "malformed", "competing"],
    )
    def test_confirmed_unidentified_run_can_continue_after_reconnect_for_review(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
        monkeypatch,
        reconnect,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        active = {"print_stats": {"state": "printing", "filename": REMOTE}}
        returned = (
            _frame("printing")
            if reconnect in {"exact", "wrong-start", "malformed"}
            else active
        )
        if reconnect == "wrong-start":
            returned["print_stats"]["run_started_at"] = START_TIME - 2
        if reconnect == "malformed":
            returned["print_stats"]["run_started_at"] = False
        eligible = reconnect not in {"wrong-start", "malformed", "competing"}

        class ReconnectWithoutHistory(_Moonraker):
            streams = 0

            async def query_status(self) -> dict[str, Any]:
                status = returned if self.streams else _frame("standby")
                return {"result": {"status": status}}

            async def subscribe_status(self, on_status, *, stop_event=None) -> None:
                assert stop_event is not None
                if self.streams == 0:
                    await on_status(_frame("standby"))
                    await on_status(active)
                    with get_session_factory().scoped_session() as session:
                        recorded = session.get_one(PrintJob, job_id)
                        assert recorded.state is PrintJobState.PRINTING
                        if reconnect == "competing":
                            competing = build_print_job(
                                session,
                                session.get_one(File, recorded.file_id),
                                printer_id=printer_id,
                                state=PrintJobState.PAUSED,
                                remote_filename=REMOTE,
                                spool_id=2,
                            )
                            competing.spool_selection_target = (
                                recorded.spool_selection_target
                            )
                            competing.start_requested_at = recorded.start_requested_at
                            competing.start_confirmed_at = recorded.start_confirmed_at
                            session.add(competing)
                            session.commit()
                    if reconnect != "recent":
                        future = utcnow() + timedelta(minutes=10)
                        _set_hub_clock(monkeypatch, future)
                    self.streams += 1
                else:
                    await on_status(returned)
                    await on_status(
                        {"print_stats": {"state": "complete", "filament_used": 1000}}
                    )
                    stop_event.set()

        async def run() -> None:
            provider = ReconnectWithoutHistory(f"http://{NON_NATIVE}")
            hub = build_hub(provider_builder=lambda printer: provider)
            await run_session(hub, printer_id, connections=2)

        asyncio.run(run())
        db_session.expire_all()
        original = db_session.get_one(PrintJob, job_id)
        external = db_session.exec(
            select(PrintJob).where(
                PrintJob.printer_id == printer_id, PrintJob.source == "external"
            )
        ).all()
        receipts = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        if eligible:
            assert original.state is PrintJobState.COMPLETED
            assert original.provider_job_id == (
                "000001" if reconnect == "exact" else None
            )
            assert external == []
            [receipt] = receipts
            assert receipt["print_job_id"] == job_id
            assert receipt["reason"] == "attempt_unverified"
            assert receipt["grams"] == pytest.approx(2.98)
        else:
            assert original.finished_at is None
            [other] = external
            assert other.state is PrintJobState.COMPLETED
            assert receipts == []
        assert spoolman_wire.decrements == []

    @pytest.mark.parametrize("late_ack", [False, True])
    def test_terminal_history_before_ack_preserves_local_review(
        self, usage_db, db_session, spoolman_wire, client, auth_headers, late_ack
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        job.state = PrintJobState.UPLOADING
        job.start_requested_at = None
        job.start_confirmed_at = None
        assert dispatch_leases.acquire(db_session, printer_id, job_id)
        db_session.commit()
        requested_at = _stage_start_intent(job_id)
        terminal = _frame("complete", 1000)
        terminal["print_stats"]["run_started_at"] = datetime.now(UTC).timestamp()

        _drive_usage(
            printer_id,
            [{"print_stats": {"state": "printing", "filename": REMOTE}}, terminal],
        )
        if late_ack:
            with get_session_factory().scoped_session() as session:
                assert not dispatch_leases.confirm_start(session, job_id, requested_at)
                session.commit()
        db_session.refresh(job)
        assert job.state is PrintJobState.COMPLETED
        assert job.start_confirmed_at is None
        assert job.provider_job_id == "000001"
        [receipt] = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        assert receipt["print_job_id"] == job_id
        assert receipt["reason"] == "attempt_unverified"
        assert receipt["effect"] == "none"
        assert spoolman_wire.decrements == []

    @pytest.mark.parametrize(
        ("terminal", "outcome"),
        [("complete", PrintJobState.COMPLETED), ("cancelled", PrintJobState.CANCELLED)],
    )
    def test_exact_terminal_bootstrap_matches_original_acknowledged_command(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
        monkeypatch,
        terminal,
        outcome,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        future = utcnow() + timedelta(minutes=10)
        _set_hub_clock(monkeypatch, future)
        report = _frame("complete", 1000)
        report["print_stats"]["state"] = terminal

        class TerminalBootstrap(_Moonraker):
            async def query_status(self) -> dict[str, Any]:
                return {"result": {"status": report}}

            async def subscribe_status(self, on_status, *, stop_event=None) -> None:
                assert stop_event is not None
                stop_event.set()

        async def run() -> None:
            hub = build_hub(
                provider_builder=lambda printer: TerminalBootstrap(
                    printer.moonraker_url
                )
            )
            await run_session(hub, printer_id)

        asyncio.run(run())
        db_session.expire_all()
        result = db_session.get_one(PrintJob, job_id)
        assert result.state is outcome
        assert result.provider_job_id == "000001"
        assert (
            db_session.exec(
                select(PrintJob).where(
                    PrintJob.printer_id == printer_id, PrintJob.source == "external"
                )
            ).all()
            == []
        )
        receipts = client.get(
            "/api/v1/spoolman/consumption-receipts", headers=auth_headers
        ).json()["items"]
        if outcome is PrintJobState.COMPLETED:
            [receipt] = receipts
            assert receipt["reason"] == "attempt_unverified"
            assert receipt["print_job_id"] == job_id
        else:
            assert receipts == []
        assert spoolman_wire.decrements == []

    @pytest.mark.parametrize("stale_acknowledgement", [True, False])
    def test_external_same_file_does_not_consume_a_stale_or_later_plan(
        self, usage_db, db_session, spoolman_wire, stale_acknowledgement: bool
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        now = utcnow()
        if stale_acknowledgement:
            job.started_at = now - timedelta(minutes=5)
            job.start_requested_at = job.started_at - timedelta(seconds=1)
            job.start_confirmed_at = job.started_at
            job.dispatch_claimed_at = job.start_requested_at
            provider_started = now
        else:
            job.state = PrintJobState.UPLOADING
            job.start_requested_at = None
            job.start_confirmed_at = None
            assert dispatch_leases.acquire(db_session, printer_id, job_id)
            provider_started = now - timedelta(seconds=5)
        db_session.commit()
        if not stale_acknowledgement:
            _stage_start_intent(job_id)

        active, complete = _frame("printing", 100), _frame("complete", 1000)
        for frame in (active, complete):
            frame["print_stats"]["run_started_at"] = provider_started.replace(
                tzinfo=UTC
            ).timestamp()
        _drive_usage(printer_id, [active, complete])

        assert spoolman_wire.decrements == []
        db_session.refresh(job)
        assert job.state is (
            PrintJobState.STARTED if stale_acknowledgement else PrintJobState.UPLOADING
        )
        external = db_session.exec(
            select(PrintJob).where(
                PrintJob.printer_id == printer_id, PrintJob.source == "external"
            )
        ).one()
        assert external.state is PrintJobState.COMPLETED
        assert external.spool_id is None

        if stale_acknowledgement:
            assert (
                printer_id
                in fleet.build_routing_snapshot(
                    db_session, {job.file_id}
                ).dispatching_printer_ids
            )
            original_start = job.started_at.replace(tzinfo=UTC)
            report = ProviderRun(
                filename=REMOTE,
                started_at=original_start,
                run_id="000000",
                outcome=RunOutcome.COMPLETED,
                status="completed",
                finished_at=original_start + timedelta(seconds=30),
                filament_used_mm=600,
            )
            job_import.import_runs(db_session, printer_id=printer_id, runs=[report])
            db_session.refresh(job)
            assert job.state is PrintJobState.COMPLETED
            assert (
                printer_id
                not in fleet.build_routing_snapshot(
                    db_session, {job.file_id}
                ).dispatching_printer_ids
            )
            assert spoolman_wire.decrements == []

    def test_a_run_after_the_known_one_closes_an_unanswered_start(
        self, usage_db, db_session, spoolman_wire
    ) -> None:
        """The printer proved it is the start's own run, on a clock five seconds slow.

        Without the answer the print still draws nothing from the spool.
        """
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        started = utcnow() - timedelta(seconds=5)
        job.state = PrintJobState.UPLOADING
        job.start_requested_at = None
        job.start_confirmed_at = None
        assert dispatch_leases.acquire(db_session, printer_id, job_id)
        db_session.commit()
        _stage_start_intent(job_id)
        db_session.refresh(job)
        epoch = started.replace(tzinfo=UTC).timestamp()
        job.last_run_before_start = asdict(
            LastRun("complete", REMOTE, run_id="000001", started_at=epoch - 3600)
        )
        db_session.commit()

        frames = [_frame("printing", 100), _frame("complete", 1000)]
        for frame in frames:
            frame["print_stats"]["run_started_at"] = epoch
        _drive_usage(printer_id, frames)

        assert db_session.exec(select(PrintJob.id)).all() == [job_id]
        db_session.refresh(job)
        assert job.state is PrintJobState.COMPLETED
        assert job.provider_started_at == started.replace(tzinfo=None)
        assert spoolman_wire.decrements == []

    def test_external_same_file_cannot_take_a_queued_attempt(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        job = db_session.get_one(PrintJob, job_id)
        job.state = PrintJobState.QUEUED
        job.hold_reason = FeedHoldReason.REQUIRED
        db_session.commit()

        _drive_usage(printer_id)

        db_session.refresh(job)
        assert job.state is PrintJobState.QUEUED
        assert job.finished_at is None
        assert job.hold_reason is not None
        assert spoolman_wire.decrements == []

    def test_newer_queued_copy_cannot_shadow_the_dispatched_copy(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        printer = db_session.get_one(Printer, printer_id)
        dispatched = db_session.get_one(PrintJob, job_id)
        artifact = db_session.get_one(File, dispatched.file_id)
        queued = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.QUEUED,
            remote_filename=REMOTE,
            spool_id=2,
        )
        queued.spool_selection_target = dispatched.spool_selection_target
        db_session.commit()

        _drive_usage(printer_id)

        db_session.refresh(dispatched)
        db_session.refresh(queued)
        assert dispatched.state is PrintJobState.COMPLETED
        assert queued.state is PrintJobState.QUEUED
        assert spoolman_wire.decrements == [(1, dispatched.filament_used_g)]

    @pytest.mark.parametrize("phase", ["printing", "complete"])
    def test_print_update_reaches_subscribers_before_ownership_probe(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        phase: str,
    ) -> None:
        printer_id, _ = _record_dispatch(db_session, NON_NATIVE, 1)

        async def run() -> None:
            entered = asyncio.Event()
            release = asyncio.Event()
            observed: list[str] = []
            calls = 0

            class DelayedProbe(_Moonraker):
                async def inspect_spoolman(self):
                    nonlocal calls
                    calls += 1
                    if calls == (1 if phase == "printing" else 2):
                        entered.set()
                        await release.wait()
                    return await super().inspect_spoolman()

            async def observe(payload):
                state = payload.get("data", {}).get("print_stats", {}).get("state")
                if state:
                    observed.append(state)

            hub = build_hub(
                provider_builder=lambda printer: DelayedProbe(printer.moonraker_url)
            )
            await hub.attach(printer_id, observe)
            session = asyncio.create_task(run_session(hub, printer_id))
            probing = asyncio.create_task(entered.wait())
            try:
                await asyncio.wait(
                    {session, probing}, return_when=asyncio.FIRST_COMPLETED
                )
                assert probing.done(), "the session ended without its ownership probe"
                assert phase in observed
            finally:
                probing.cancel()
                release.set()
                await session

        asyncio.run(run())

    @pytest.mark.parametrize(
        "before_claim", [True, False], ids=["before-claim", "after-claim"]
    )
    def test_opt_out_only_fences_the_uncommitted_authorization(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        monkeypatch: pytest.MonkeyPatch,
        before_claim: bool,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        claim = spool_consumption._claim

        def opt_out(factory, completion, observation):
            def change_target() -> None:
                with factory.session() as session:
                    runtime_config.set_spoolman_write_enabled(session, False)
                    runtime_config.set_spoolman_config(
                        session, base_url=REPLACEMENT_SPOOLMAN
                    )

            if before_claim:
                change_target()
            dispatch = claim(factory, completion, observation)
            if not before_claim:
                change_target()
            return dispatch

        monkeypatch.setattr(spool_consumption, "_claim", opt_out)

        _finish(printer_id, job_id)

        assert spoolman_wire.destinations == (
            [] if before_claim else ["spoolman.invalid"]
        )

    def test_late_history_uses_the_measured_spools_original_mass_inputs(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        client,
        auth_headers,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        profile = build_filament_profile(
            db_session,
            spoolman_filament_id=17,
            diameter_mm=2.85,
            density_g_cm3=1.5,
        )
        job = db_session.get_one(PrintJob, job_id)
        job.spool_filament_id = 17
        db_session.commit()
        start = _frame("printing")
        start["print_stats"].pop("filament_used")
        _drive_usage(printer_id, [start, {"print_stats": {"state": "complete"}}])
        runtime_config.set_spoolman_config(db_session, base_url=REPLACEMENT_SPOOLMAN)
        profile.diameter_mm = 1.75
        profile.density_g_cm3 = 1.24
        db_session.commit()
        physical_start = datetime.fromtimestamp(START_TIME, UTC)
        report = ProviderRun(
            filename=REMOTE,
            started_at=physical_start,
            run_id="000001",
            outcome=RunOutcome.COMPLETED,
            status="completed",
            finished_at=physical_start + timedelta(seconds=90),
            filament_used_mm=1000.0,
        )
        with get_session_factory().session() as session:
            job_import.import_runs(session, printer_id=printer_id, runs=[report])

        page = client.get("/api/v1/spoolman/consumption-receipts", headers=auth_headers)
        [held] = page.json()["items"]
        assert held["grams"] == pytest.approx(9.57)
        assert held["target_matches_current"] is False
        assert spoolman_wire.decrements == []

    def test_profile_change_with_conflicting_grams_holds_live_debit(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        profile = build_filament_profile(
            db_session,
            spoolman_filament_id=17,
            diameter_mm=2.85,
            density_g_cm3=1.5,
        )
        profile_id = profile.id
        job = db_session.get_one(PrintJob, job_id)
        job.spool_filament_id = 17
        job.production_rates = JobCostRates(
            currency="USD",
            machine_per_hour=12,
            material_per_kg=None,
            slicer_seconds=3600,
            slicer_grams=20,
        ).model_dump()
        db_session.commit()

        def change_profile() -> None:
            with get_session_factory().session() as session:
                session.get_one(FilamentProfile, profile_id).density_g_cm3 = 1.24
                session.commit()

        _finish(
            printer_id,
            job_id,
            change_profile,
            frames=[_frame("printing", 1000.0), {"print_stats": {"state": "complete"}}],
        )

        assert spoolman_wire.decrements == []

    @pytest.mark.parametrize("print_duration", [99.0, None], ids=["steady", "absent"])
    def test_total_duration_reset_invalidates_the_verified_run(
        self,
        usage_db,
        db_session,
        spoolman_wire,
        print_duration: float | None,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        initial = _frame("printing", 500.0)
        initial["print_stats"].update(total_duration=125.0, print_duration=99.0)
        reset = {"total_duration": 101.0, "filament_used": 750.0}
        if print_duration is not None:
            reset["print_duration"] = print_duration

        _finish(
            printer_id,
            job_id,
            frames=[initial, {"print_stats": reset}, _frame("complete", 1000.0)],
        )

        assert spoolman_wire.decrements == []

    def test_independent_duration_channels_accept_sparse_samples(
        self,
        usage_db,
        db_session,
        spoolman_wire,
    ) -> None:
        printer_id, job_id = _record_dispatch(db_session, NON_NATIVE, 1)
        initial = _frame("printing", 500.0)
        initial["print_stats"].update(total_duration=125.0, print_duration=99.0)

        grams = _finish(
            printer_id,
            job_id,
            frames=[
                initial,
                {"print_stats": {"print_duration": 101.0}},
                {"print_stats": {"total_duration": 130.0, "filament_used": 750.0}},
                _frame("complete", 1000.0),
            ],
        )

        assert spoolman_wire.decrements == [(1, grams)]
