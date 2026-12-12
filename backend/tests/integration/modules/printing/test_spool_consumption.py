"""Persisted measurement evidence at completion and at the Spoolman request."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from threading import Event
from uuid import uuid4

import httpx
import pytest
from printstash_core.printers.moonraker_spoolman import SpoolmanComponentAbsent
from sqlmodel import Session, create_engine, select

from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import FilamentProfile, Printer, PrintJob, PrintJobState
from app.db.models.spool_consumption import (
    SpoolConsumptionReason,
    SpoolConsumptionReceipt,
    SpoolConsumptionState,
)
from app.db.session import SessionFactory, SQLiteSessionFactory, get_session_factory
from app.db.url import normalize_database_url
from app.modules.administration import runtime_config
from app.modules.printing import (
    filament_sync,
    print_results,
    print_spools,
    spool_consumption,
    spoolman,
    spoolman_editing,
)
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_gcode_artifact,
    build_filament_profile,
    build_print_job,
    build_printer,
    build_user,
)

SPOOLMAN = "http://spoolman.invalid"
SPOOL_ID = 23
FILAMENT_ID = 17


def _watched_attempt(factory: SessionFactory):
    now = utcnow().replace(tzinfo=None)
    started_at = now - timedelta(seconds=2)
    with factory.session() as session:
        runtime_config.set_spoolman_config(session, base_url=SPOOLMAN)
        runtime_config.set_spoolman_enabled(session, True)
        runtime_config.set_spoolman_write_enabled(session, True)
        profile = build_filament_profile(
            session,
            spoolman_filament_id=FILAMENT_ID,
            diameter_mm=2.85,
            density_g_cm3=1.5,
        )
        printer = build_printer(
            session, name="Voron", moonraker_url="http://voron.invalid"
        )
        artifact = a_gcode_artifact(session, "voron")
        job = build_print_job(
            session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            source="vault",
            started_at=started_at,
            provider_started_at=started_at,
            provider_job_id="17",
        )
        job.start_requested_at = started_at - timedelta(seconds=1)
        job.start_confirmed_at = started_at
        actor = build_user(session, superuser=True)
        edit, config = spoolman_editing.read(session)
        target = spoolman_editing.inventory_target(edit, config)
        proof = print_spools.verify_selection_target(session, actor, target)
        assert proof is not None
        plan = print_spools.plan_from_legacy(SPOOL_ID, None, FILAMENT_ID)
        print_spools.stage_plan(session, job, plan, selection_target=proof)
        session.commit()
        printer_id, job_id, profile_id = printer.id, job.id, profile.id
        assert printer_id is not None and job_id is not None and profile_id is not None
        identity = spool_consumption.RunIdentity(job.remote_filename, "17", started_at)
        version, printer_version = edit.edit_epoch, printer.edit_version
    settings = spool_consumption.start_settings(
        factory, printer_id, printer_version, version, job_id, identity
    )
    assert settings is not None
    observation = SpoolmanComponentAbsent(utcnow(), uuid4())
    start = spool_consumption.WatchedStart(identity, settings[0], SPOOL_ID, observation)
    assert spool_consumption.remember_start(factory, printer_id, job_id, start)
    return printer_id, job_id, profile_id, start


def _complete(
    factory: SessionFactory,
    printer_id: int,
    job_id: int,
    *,
    legacy_mm: float | None,
    legacy_grams: float | None,
    measured: spool_consumption.MeasuredRun | None,
    observed: spool_consumption.ObservedRunMeasurement | None = None,
):
    with factory.session() as session:
        printer = session.get_one(Printer, printer_id)
        job = session.get_one(PrintJob, job_id)
        job.state = PrintJobState.COMPLETED
        job.finished_at = utcnow()
        job.filament_used_mm = legacy_mm
        job.filament_used_g = legacy_grams
        session.add(job)
        if measured is not None and observed is None:
            observed = spool_consumption.ObservedRunMeasurement(
                measured.start.identity, measured.used_mm
            )
        completion = spool_consumption.stage_completion(
            session, job, printer, measured, observed=observed
        )
        session.commit()
        return completion.dispatch if completion is not None else None


def _receipt(session: Session, job_id: int) -> SpoolConsumptionReceipt | None:
    return session.exec(
        select(SpoolConsumptionReceipt).where(
            SpoolConsumptionReceipt.print_job_id == job_id
        )
    ).one_or_none()


@pytest.fixture
def usage_wire(monkeypatch: pytest.MonkeyPatch):
    requests = []

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "spoolman.invalid"
        if request.method == "GET" and request.url.path == "/api/v1/filament":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": FILAMENT_ID,
                        "name": "Synced PLA",
                        "material": "PLA",
                        "diameter": 1.75,
                        "density": 1.24,
                    }
                ],
            )
        assert request.method == "PUT" and request.url.path == "/api/v1/spool/23/use"
        requests.append(json.loads(request.content)["use_weight"])
        return httpx.Response(200, json={"id": SPOOL_ID})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(spoolman, "get_http_client", lambda: client)
    try:
        yield requests
    finally:
        asyncio.run(client.aclose())


@pytest.fixture
def postgres_usage():
    url = fresh_postgres_database("spool_consumption_basis")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    try:
        yield SQLiteSessionFactory(engine)
    finally:
        engine.dispose()


class TestLiveMeasurement:
    def test_live_completion_uses_saved_mass_inputs(self, threaded_hub_db):
        factory = get_session_factory()
        printer_id, job_id, profile_id, start = _watched_attempt(factory)
        with factory.session() as session:
            profile = session.get_one(FilamentProfile, profile_id)
            profile.diameter_mm, profile.density_g_cm3 = 1.75, 1.24
            session.commit()

        assert (
            _complete(
                factory,
                printer_id,
                job_id,
                legacy_mm=1000.0,
                legacy_grams=2.98,
                measured=None,
                observed=spool_consumption.ObservedRunMeasurement(
                    start.identity, 1000.0
                ),
            )
            is None
        )

        with factory.session() as session:
            job = session.get_one(PrintJob, job_id)
            receipt = _receipt(session, job_id)
            assert (job.filament_used_mm, job.filament_used_g) == (1000.0, 9.57)
            assert (
                receipt is not None
                and receipt.state is SpoolConsumptionState.NEEDS_REVIEW
            )
            assert receipt.grams == 9.57

    @pytest.mark.parametrize(
        "initial", [None, 0.0], ids=["unmeasured", "preliminary-zero"]
    )
    def test_sparse_completion_leaves_awaiting_history(self, threaded_hub_db, initial):
        factory = get_session_factory()
        printer_id, job_id, _, _ = _watched_attempt(factory)

        assert (
            _complete(
                factory,
                printer_id,
                job_id,
                legacy_mm=initial,
                legacy_grams=initial,
                measured=None,
            )
            is None
        )

        with factory.session() as session:
            job = session.get_one(PrintJob, job_id)
            receipt = _receipt(session, job_id)
            assert (job.filament_used_mm, job.filament_used_g) == (None, None)
            assert (
                receipt is not None and receipt.state is SpoolConsumptionState.OBSERVING
            )

    def test_explicit_final_zero_closes_observation(self, threaded_hub_db):
        factory = get_session_factory()
        printer_id, job_id, _, start = _watched_attempt(factory)

        assert (
            _complete(
                factory,
                printer_id,
                job_id,
                legacy_mm=1000.0,
                legacy_grams=9.57,
                measured=spool_consumption.MeasuredRun(start, 0.0),
            )
            is None
        )

        with factory.session() as session:
            job = session.get_one(PrintJob, job_id)
            assert (job.filament_used_mm, job.filament_used_g) == (0.0, 0.0)
            assert _receipt(session, job_id) is None


class TestClaimMeasurement:
    def test_claim_rejects_drift_that_rounds_to_same_grams(
        self, threaded_hub_db, usage_wire
    ):
        factory = get_session_factory()
        printer_id, job_id, profile_id, start = _watched_attempt(factory)
        completion = _complete(
            factory,
            printer_id,
            job_id,
            legacy_mm=1000.0,
            legacy_grams=9.57,
            measured=spool_consumption.MeasuredRun(start, 1000.0),
        )
        assert completion is not None
        with factory.session() as session:
            session.get_one(FilamentProfile, profile_id).density_g_cm3 = 1.50001
            session.commit()

        asyncio.run(
            spool_consumption.dispatch_once(
                factory, completion, start.observation, lambda: True
            )
        )

        assert usage_wire == []
        with factory.session() as session:
            receipt = _receipt(session, job_id)
            assert (
                receipt is not None
                and receipt.reason is SpoolConsumptionReason.ATTEMPT_UNVERIFIED
            )
            assert receipt.grams == 9.57

    @pytest.mark.postgres
    @pytest.mark.asyncio
    async def test_claim_uses_admitted_measurement_during_filament_sync(
        self, postgres_usage, usage_wire, monkeypatch: pytest.MonkeyPatch
    ):
        factory = postgres_usage
        printer_id, job_id, profile_id, start = _watched_attempt(factory)
        completion = _complete(
            factory,
            printer_id,
            job_id,
            legacy_mm=1000.0,
            legacy_grams=9.57,
            measured=spool_consumption.MeasuredRun(start, 1000.0),
        )
        assert completion is not None
        read_basis, sync_committed = Event(), Event()
        mass_basis = print_results.filament_mass_basis

        def finish_basis_read(session: Session, job: PrintJob):
            basis = mass_basis(session, job)
            read_basis.set()
            assert sync_committed.wait(timeout=5), "filament sync did not commit"
            return basis

        monkeypatch.setattr(print_results, "filament_mass_basis", finish_basis_read)
        async with asyncio.TaskGroup() as group:
            group.create_task(
                spool_consumption.dispatch_once(
                    factory, completion, start.observation, lambda: True
                )
            )
            try:
                assert await asyncio.to_thread(read_basis.wait, 5), (
                    "claim did not read mass inputs"
                )
                with factory.session() as sync_session:
                    result = await filament_sync.sync_from_spoolman(sync_session)
                    assert result.updated == 1
            finally:
                sync_committed.set()

        assert usage_wire == [9.57]
        with factory.session() as session:
            profile = session.get_one(FilamentProfile, profile_id)
            assert (profile.diameter_mm, profile.density_g_cm3) == (1.75, 1.24)
            receipt = _receipt(session, job_id)
            assert (
                receipt is not None and receipt.state is SpoolConsumptionState.APPLIED
            )
            assert (receipt.spool_id, receipt.grams) == (SPOOL_ID, 9.57)
