"""Meter intent survives a missed handoff, and printer dispatch has its own lane.

Use the real durable engine with SQLite on disk. Only device I/O and, in the
handoff test, delivery to an unavailable engine are substituted.
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from printstash_core.printers import Capability, LastRun, PrintArtifactFormat
from pydantic import SecretStr
from sqlmodel import Session, col, select

from app.core.config import ProcessRole, _overlay, settings
from app.core.time import utcnow
from app.db.models import (
    Job,
    JobKind,
    JobState,
    LaneName,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
    User,
)
from app.db.models.energy import EnergyHealth, EnergyReading, EnergyWork
from app.db.models.energy import EnergyProvider as ConnectionProvider
from app.db.session import get_session_factory
from app.modules.printing import dispatch_wake
from app.modules.printing import jobs as printer_jobs
from app.modules.printing.energy import (
    EnergyError,
    EnergyProvider,
    ErrorCode,
    HomeAssistantSelection,
    MeterReading,
    ReadingQuality,
    SensorSemantics,
    SourceIdentity,
    SourceUnit,
    bindings,
    collector,
    connections,
    sampling,
)
from app.modules.printing.energy import (
    jobs as energy_jobs,
)
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.printer_provider import ProviderCapabilities
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work import catalog as work_catalog
from app.modules.work import executors, service
from app.modules.work.catalog import WorkCatalog
from app.modules.work.contracts import JobSubmission, Submission, SubmitOutcome
from app.modules.work.reconciler import run_pass
from app.runtime.engine.inline import InlineJobEngine
from app.schemas.energy import BindingWrite, ConnectionCreate, ProbeRequest
from tests.contract.modules.work._harness import DbosHarness, shared_app_db
from tests.factories.identity import build_user
from tests.factories.printers import build_print_job, build_printer
from tests.factories.scenarios import a_gcode_artifact

ENERGY = JobKind.PRINTING_ENERGY
DISPATCH = JobKind.PRINTING_DISPATCH
LANES = [LaneName.NETWORK, LaneName.PRINTING, LaneName.MAINTENANCE, LaneName.RECONCILE]


def meter_catalog() -> WorkCatalog:
    return WorkCatalog(
        [
            next(item for item in energy_jobs.definitions() if item.name == ENERGY),
            next(item for item in printer_jobs.definitions() if item.name == DISPATCH),
            settlement_jobs.definition(),
        ]
    )


def report(entity: str, *, value: int = 1_000) -> MeterReading:
    now = utcnow()
    power = entity.startswith("sensor.power_")
    return MeterReading(
        SourceIdentity(
            EnergyProvider.HOME_ASSISTANT,
            "synthetic-hub",
            entity,
            SourceUnit.WATT if power else SourceUnit.WATT_HOUR,
            SensorSemantics.INSTANTANEOUS
            if power
            else SensorSemantics.TOTAL_INCREASING,
        ),
        value,
        ReadingQuality.REPORTED,
        now,
        now.isoformat(),
        now,
        now,
    )


def stage_channels(
    session: Session,
    actor: User,
    count: int,
    inline: InlineJobEngine,
    *,
    active: bool = False,
    include_power: bool = False,
) -> list[int]:
    connection = connections.create(
        session,
        actor,
        ConnectionCreate(
            name="Synthetic hub",
            provider=ConnectionProvider.HOME_ASSISTANT,
            endpoint="https://meter.invalid",
            token=SecretStr("synthetic-token"),
        ),
    )
    probes = []
    for channel in range(count):
        selection = ProbeRequest(
            version=connection.version,
            physical_id=f"synthetic-outlet-{channel}",
            energy_entity=f"sensor.energy_{channel}",
            power_entity=f"sensor.power_{channel}" if include_power else None,
        )
        probes.append(connections.queue_probe(session, actor, connection.id, selection))
    inline.drain()
    identities = []
    for probe in probes:
        printer = build_printer(
            session,
            status=PrinterStatus.PRINTING if active else PrinterStatus.READY,
        )
        assert printer.id is not None
        row = bindings.bind(
            session,
            actor,
            printer.id,
            BindingWrite(probe_id=probe.probe_id, previous_id=None, immediate=active),
        )
        identities.append(row.id)
    return identities


@pytest.fixture
def isolated_sqlite(tmp_path: Path) -> Iterator[None]:
    with shared_app_db(tmp_path / "application.sqlite"):
        yield


@pytest.fixture
def actor(isolated_sqlite: None, db_session: Session) -> User:
    row = build_user(db_session, superuser=True)
    db_session.commit()
    return row


@pytest.fixture
def channels(
    request: pytest.FixtureRequest,
    actor: User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> list[int]:
    async def read(
        _client: collector.HomeAssistantClient, selection: HomeAssistantSelection
    ) -> MeterReading:
        return report(selection.entity_id)

    monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
    catalog = meter_catalog()
    inline = InlineJobEngine(catalog)
    inline.launch(listen_lanes=None)
    work_catalog.bind(inline, catalog)
    try:
        return stage_channels(db_session, actor, getattr(request, "param", 1), inline)
    finally:
        inline.shutdown()
        work_catalog.bind(None, None)


@pytest.fixture
def durable(
    channels: list[int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[DbosHarness]:
    catalog = meter_catalog()
    engine = DbosHarness(
        catalog,
        f"sqlite:///{tmp_path / 'engine.sqlite'}",
        tick_seconds=3600,
        listen_lanes=LANES,
    )
    work_catalog.bind(engine.engine, catalog)
    register_executor(engine, monkeypatch)
    try:
        yield engine
    finally:
        engine.close()
        executors.deregister()
        executors.reset_executor_id()
        work_catalog.bind(None, None)


def register_executor(engine: DbosHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(_overlay, "executor_id", engine.engine.executor_id)
    executors.reset_executor_id()
    executors.register(role=ProcessRole.ALL, lanes=LANES)


def recurring_work() -> list[EnergyWork]:
    with get_session_factory().scoped_session() as session:
        return list(
            session.exec(
                select(EnergyWork).where(col(EnergyWork.binding_id).is_not(None))
            )
        )


def readings() -> list[EnergyReading]:
    with get_session_factory().scoped_session() as session:
        return list(session.exec(select(EnergyReading)))


def sample_job(work_id: UUID) -> Job:
    with get_session_factory().scoped_session() as session:
        return session.exec(
            select(Job)
            .where(Job.kind == ENERGY, Job.subject_key == sampling.subject(work_id))
            .order_by(col(Job.created_at).desc())
            .limit(1)
        ).one()


class TestSamplingRecovery:
    def test_recovers_an_undelivered_sample(
        self,
        durable: DbosHarness,
        channels: list[int],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (work,) = recurring_work()
        send = durable.engine.submit

        def unavailable(dispatch: Submission) -> SubmitOutcome:
            if isinstance(dispatch, JobSubmission):
                raise ConnectionError("synthetic delivery interruption")
            return send(dispatch)

        with monkeypatch.context() as patch:
            patch.setattr(durable.engine, "submit", unavailable)
            run_pass(ENERGY)
            pending = sample_job(work.id)
            assert pending.state is JobState.QUEUED
            assert not readings()

        executors.deregister()
        durable.restart_as("sample-recovery")
        register_executor(durable, monkeypatch)
        run_pass(ENERGY)
        durable.wait_for(lambda: durable.state(pending.id) is JobState.COMPLETED)
        (point,) = readings()
        assert point.binding_id == channels[0]
        assert point.value == 1_000

    @pytest.mark.parametrize("channels", [1, 10, 50], indirect=True)
    def test_dispatch_advances_while_the_meter_lane_is_occupied(
        self,
        durable: DbosHarness,
        channels: list[int],
        db_session: Session,
        actor: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        entered = Event()
        release = Event()
        read_finished = Event()
        slots = min(len(channels), settings.jobs_network_concurrency)
        active_reads = 0
        # The barrier controls the test. Give the collector more time than the
        # observer's deadline so a provider timeout cannot release a lane slot.
        monkeypatch.setattr(collector, "PASS_TIMEOUT", 60)

        async def read(
            _client: collector.HomeAssistantClient, selection: HomeAssistantSelection
        ) -> MeterReading:
            nonlocal active_reads
            active_reads += 1
            if active_reads == slots:
                entered.set()
            try:
                await asyncio.to_thread(release.wait)
                if selection.entity_id == "sensor.energy_0":
                    raise EnergyError(ErrorCode.TIMEOUT, retry_after_seconds=300)
                return report(selection.entity_id)
            finally:
                active_reads -= 1
                read_finished.set()

        monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
        provider = AsyncMock()
        provider.capabilities = ProviderCapabilities(
            supported=frozenset({Capability.START, Capability.UPLOAD}),
            accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
        )
        provider.last_run = AsyncMock(
            return_value=LastRun(state="standby", filename=None, history_empty=True)
        )
        monkeypatch.setattr(
            printer_jobs, "_provider_builder", lambda _printer: provider
        )
        printer = build_printer(db_session)
        artifact = a_gcode_artifact(db_session, dispatchable=True)
        get_backend().write_bytes(b"G28\n", artifact.path)
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            requested_by=actor.id,
            routing_strategy=RoutingStrategy.MANUAL,
        )
        assert job.id is not None
        job_id = job.id
        filename = artifact.original_filename
        db_session.commit()

        def dispatch_started() -> bool:
            with get_session_factory().scoped_session() as session:
                queued = session.get(PrintJob, job_id)
                return queued is not None and queued.state is PrintJobState.STARTED

        try:
            run_pass(ENERGY)
            durable.wait_for(entered.is_set)
            dispatch_wake.wake_dispatch()
            durable.wait_for(dispatch_started)
            assert not read_finished.is_set()
            provider.start.assert_awaited_once_with(filename)
        finally:
            release.set()
        durable.wait_for(
            lambda: all(
                row.health is not EnergyHealth.CHECKING for row in recurring_work()
            )
        )

    @pytest.mark.parametrize("channels", [1, 10, 50], indirect=True)
    def test_recovers_only_the_failed_channels(
        self,
        durable: DbosHarness,
        channels: list[int],
        actor: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        failed_channels = set(channels[::10])
        fail = {f"sensor.energy_{index}" for index in range(0, len(channels), 10)}

        async def read(
            _client: collector.HomeAssistantClient, selection: HomeAssistantSelection
        ) -> MeterReading:
            if selection.entity_id in fail:
                raise EnergyError(ErrorCode.TIMEOUT, retry_after_seconds=300)
            return report(selection.entity_id)

        monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
        run_pass(ENERGY)
        durable.wait_for(
            lambda: all(
                row.health in (EnergyHealth.CONNECTED, EnergyHealth.DELAYED)
                for row in recurring_work()
            )
        )
        assert {point.binding_id for point in readings()} == set(
            channels
        ) - failed_channels
        assert {
            row.binding_id
            for row in recurring_work()
            if row.error_code == ErrorCode.TIMEOUT
        } == failed_channels

        failed_jobs = [
            sample_job(row.id).id
            for row in recurring_work()
            if row.binding_id in failed_channels
        ]
        durable.wait_for(
            lambda: all(
                durable.state(identity) is JobState.FAILED for identity in failed_jobs
            )
        )
        fail.clear()
        for identity in failed_jobs:
            service.retry(identity, actor=actor)
        durable.wait_for(
            lambda: all(
                durable.state(identity) is JobState.COMPLETED
                for identity in failed_jobs
            )
        )
        assert sorted(point.binding_id for point in readings()) == sorted(channels)
        assert all(
            row.failures == 0 and row.lease_id is None for row in recurring_work()
        )
