"""Verified spool commitments across real SQL transactions."""

from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from threading import Barrier

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import Engine, event
from sqlmodel import Session, create_engine, select

from app.core.errors import OperationError
from app.db.migrate import run_migrations
from app.db.models import File, Printer, PrintJob, PrintJobState, SystemConfig, User
from app.db.models.spool_consumption import SpoolConsumptionResolution
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
    override_session_factory,
)
from app.db.transactions import begin_write
from app.db.url import normalize_database_url
from app.modules.printing import print_spools, spoolman, spoolman_editing
from app.modules.printing import spool_reservations as stock
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_system_config,
    build_user,
)
from tests.factories.stock_reservations import build_plain_demand

PLAN = print_spools.plan_from_legacy(7, "Black PLA", 42)


@dataclass(frozen=True)
class StockDatabase:
    engine: Engine
    actor_id: int
    auth_version: int
    file_id: int
    target: str
    inventory: list[dict]

    @property
    def actor(self) -> stock.StockActor:
        return stock.StockActor(self.actor_id, self.auth_version)

    @property
    def candidate(self) -> stock.StockCandidate:
        return stock.StockCandidate(self.file_id, None, PLAN, self.target)


def roll(
    spool_id: int, remaining: int, *, material: str = "PLA", location: str | None = None
) -> dict:
    return {
        "id": spool_id,
        "remaining_weight": remaining,
        "location": location,
        "filament": {"id": 42, "material": material, "color_hex": "000000"},
    }


def admit(
    session: Session,
    database: StockDatabase,
    observation: stock.StockObservation,
    *,
    direct: bool,
    position: int = 0,
    printer: Printer | None = None,
) -> tuple[PrintJob, stock.StockDecision]:
    job = build_print_job(
        session,
        session.get_one(File, database.file_id),
        requested_by=database.actor_id,
        queue_position=position,
        printer=printer,
        state=PrintJobState.UPLOADING if direct else PrintJobState.QUEUED,
    )
    print_spools.stage_plan(
        session,
        job,
        PLAN,
        selection_target=print_spools.VerifiedSpoolTarget(database.target),
    )
    decision = stock.stage_admission(
        session, database.actor, job, database.candidate, observation, direct=direct
    )
    session.commit()
    return job, decision


@pytest_asyncio.fixture
async def stock_db(
    request: pytest.FixtureRequest, tmp_path, monkeypatch
) -> AsyncIterator[StockDatabase]:
    url = (
        fresh_postgres_database("spool_reservations")
        if getattr(request, "param", "sqlite") == "postgres"
        else f"sqlite:///{tmp_path / 'stock.sqlite'}"
    )
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _set_sqlite_pragmas)
    previous_factory = get_session_factory()
    override_session_factory(SQLiteSessionFactory(engine))
    inventory = [roll(7, 100)]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=inventory))
    client = httpx.AsyncClient(transport=transport)
    monkeypatch.setattr(spoolman, "get_http_client", lambda: client)
    try:
        with Session(engine) as session:
            user = build_user(session, superuser=True)
            build_system_config(
                session, spoolman_enabled=True, spoolman_base_url="http://spool.test"
            )
            artifact = build_file(
                session,
                build_model(session),
                filename="plate.gcode",
                metadata={"filament_weight_g": 60, "material_type": "PLA"},
            )
            build_plain_demand(session, artifact, 60)
            edit, config = spoolman_editing.read(session)
            target = spoolman_editing.inventory_target(edit, config)
            assert (
                target is not None and user.id is not None and artifact.id is not None
            )
            environment = StockDatabase(
                engine, user.id, user.auth_version, artifact.id, target, inventory
            )
        yield environment
    finally:
        await client.aclose()
        override_session_factory(previous_factory)
        engine.dispose()


class TestSpoolReservations:
    @pytest.mark.asyncio
    async def test_second_plate_has_a_twenty_gram_shortage(
        self, stock_db: StockDatabase
    ):
        actor = stock_db.actor
        observation = await stock.observe(actor, stock_db.target)
        with Session(stock_db.engine) as session:
            begin_write(session, immediate=True)
            for position in range(1, 3):
                job = build_print_job(
                    session,
                    session.get_one(File, stock_db.file_id),
                    queue_position=position,
                    requested_by=stock_db.actor_id,
                )
                print_spools.stage_plan(
                    session,
                    job,
                    PLAN,
                    selection_target=print_spools.VerifiedSpoolTarget(stock_db.target),
                )
                decision = stock.stage_admission(
                    session,
                    actor,
                    job,
                    stock_db.candidate,
                    observation,
                )
                session.commit()
                if position == 1:
                    assert decision.granted
            assert job.id is not None and stock.is_held(session, job.id)
        (shortage,) = decision.shortages
        assert shortage.missing_g == Decimal(20)
        assert shortage.balance.reserved_g == Decimal(60)
        assert shortage.balance.free_g == Decimal(40)

    @pytest.mark.parametrize(
        "stock_db",
        ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)],
        indirect=True,
    )
    @pytest.mark.asyncio
    async def test_only_one_session_commits_capacity(self, stock_db: StockDatabase):
        actor = stock_db.actor
        observation = await stock.observe(actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = session.get_one(File, stock_db.file_id)
            job_ids = [
                job.id
                for _ in range(2)
                if (
                    job := build_print_job(
                        session,
                        artifact,
                        state=PrintJobState.UPLOADING,
                        requested_by=stock_db.actor_id,
                    )
                ).id
                is not None
            ]
        start = Barrier(2)

        def send(job_id: int) -> bool:
            with Session(stock_db.engine) as session:
                start.wait(timeout=10)
                begin_write(session, immediate=True)
                job = session.exec(
                    select(PrintJob).where(PrintJob.id == job_id).with_for_update()
                ).one()
                stock.lock_stock(session)
                print_spools.stage_plan(
                    session,
                    job,
                    PLAN,
                    selection_target=print_spools.VerifiedSpoolTarget(stock_db.target),
                )
                decision = stock.stage_admission(
                    session,
                    actor,
                    job,
                    stock_db.candidate,
                    observation,
                    direct=True,
                )
                if decision.granted:
                    session.commit()
                else:
                    session.rollback()
                return decision.granted

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(send, job_id) for job_id in job_ids]
            assert sorted(result.result(timeout=20) for result in results) == [
                False,
                True,
            ]
        with Session(stock_db.engine) as session:
            candidate = stock_db.candidate
            decision = stock.evaluate(
                session, actor, candidate, observation, direct=True
            )
            assert decision.shortages[0].balance.reserved_g == Decimal(60)
            assert (
                len(
                    session.exec(
                        select(PrintJob).where(
                            PrintJob.spool_selection_target == stock_db.target
                        )
                    ).all()
                )
                == 1
            )

    @pytest.mark.asyncio
    async def test_cancellation_keeps_hold_until_review(self, stock_db: StockDatabase):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            first, _ = admit(session, stock_db, observation, direct=False, position=1)
            second, refused = admit(
                session, stock_db, observation, direct=False, position=2
            )
            assert not refused.granted and second.id is not None
            stock.lock_stock(session)
            first.state = PrintJobState.CANCELLED
            session.commit()
            current = stock.read_queue(
                session, stock_db.actor, observation, job_ids=[second.id]
            )
            assert current[second.id].reason == stock.StockReason.REVIEW_REQUIRED
            assert current[second.id].balances[0].free_g == Decimal(100)
            assert stock.is_held(session, second.id)
            assert stock.stage_release(
                session, stock_db.actor, second, observation
            ).granted
            session.commit()
            assert not stock.is_held(session, second.id)

    @pytest.mark.asyncio
    async def test_preview_offers_located_compatible_replacement(
        self, stock_db: StockDatabase
    ):
        stock_db.inventory.extend(
            [
                roll(8, 80, location="Shelf A"),
                roll(9, 100),
                roll(10, 100, material="PETG", location="Shelf B"),
            ]
        )
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            decisions = stock.evaluate_batch(
                session, stock_db.actor, stock_db.candidate, observation, quantity=2
            )
        assert decisions[0].granted
        assert decisions[1].required_g == {7: Decimal(60)}
        assert [choice.spool_id for choice in decisions[1].alternatives[7]] == [8]

    @pytest.mark.asyncio
    async def test_margin_reduces_free_at_exact_fit(self, stock_db: StockDatabase):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            stock.stage_margin(session, stock_db.actor, Decimal(40), expected_version=1)
            session.commit()
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, observation
            )
        assert decision.granted
        assert decision.balances[0].free_g == Decimal(60)
        assert decision.balances[0].margin_g == Decimal(40)

    @pytest.mark.asyncio
    async def test_outstanding_observation_cannot_cross_accounting_change(
        self,
        stock_db: StockDatabase,
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            stock.stage_accounting_change(session, stock_db.target, 7)
            session.commit()
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, observation
            )
        assert decision.reason == stock.StockReason.OBSERVATION_STALE
        assert decision.balances[0].free_g is None

    @pytest.mark.asyncio
    async def test_rechecks_saved_material_identity(self, stock_db: StockDatabase):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            job, granted = admit(session, stock_db, observation, direct=False)
            assert granted.granted
            stock_db.inventory[0] = roll(7, 100, material="PETG")
            session.rollback()
            refreshed = await stock.observe(stock_db.actor, stock_db.target)
            refused = stock.stage_claim(session, stock_db.actor, job, refreshed)
        assert refused.reason == stock.StockReason.SELECTION_CHANGED

    @pytest.mark.asyncio
    async def test_uncertain_command_keeps_free_unknown_after_remote_weight_changes(
        self,
        stock_db: StockDatabase,
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            job, granted = admit(session, stock_db, observation, direct=True)
            assert granted.granted
            assert stock.stage_start(session, stock_db.actor, job, observation).granted
            session.commit()
            stock_db.inventory[0] = roll(7, 40)
            refreshed = await stock.observe(stock_db.actor, stock_db.target)
            refused = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, refreshed
            )
        assert refused.reason == stock.StockReason.ACCOUNTING_PENDING
        assert refused.balances[0].observed_g == Decimal(40)
        assert refused.balances[0].reserved_g == Decimal(60)
        assert refused.balances[0].free_g is None

    @pytest.mark.asyncio
    async def test_unresolved_terminal_commitment_survives_purge(
        self, stock_db: StockDatabase
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            job, granted = admit(session, stock_db, observation, direct=True)
            assert granted.granted
            assert stock.stage_start(session, stock_db.actor, job, observation).granted
            stock.stage_terminal(session, job)
            session.commit()
            session.delete(job)
            session.commit()
            (item,) = stock.read_accounting(session, stock_db.actor)
            assert item.job_id is None
            assert item.spool_ids == (7,)
            session.rollback()
            refreshed = await stock.observe(stock_db.actor, stock_db.target)
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, refreshed
            )
        assert decision.reason == stock.StockReason.ACCOUNTING_PENDING

    @pytest.mark.asyncio
    async def test_terminal_review_requires_new_stock_observation(
        self, stock_db: StockDatabase
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            job, granted = admit(session, stock_db, observation, direct=True)
            assert granted.granted
            assert stock.stage_start(session, stock_db.actor, job, observation).granted
            stock.stage_terminal(session, job)
            session.commit()
            before = await stock.observe(stock_db.actor, stock_db.target)
            (item,) = stock.read_accounting(session, stock_db.actor)
            stock.stage_accounting_review(
                session,
                stock_db.actor,
                item.attempt_id,
                expected_version=item.version,
                resolutions={7: SpoolConsumptionResolution.ALREADY_ACCOUNTED},
            )
            session.commit()
            assert (
                stock.evaluate(
                    session, stock_db.actor, stock_db.candidate, before
                ).reason
                == stock.StockReason.OBSERVATION_STALE
            )
            session.rollback()
            stock_db.inventory[0] = roll(7, 70)
            after = await stock.observe(stock_db.actor, stock_db.target)
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, after
            )
        assert decision.granted
        assert decision.balances[0].free_g == Decimal(70)

    @pytest.mark.asyncio
    async def test_revoked_actor_cannot_use_observation(self, stock_db: StockDatabase):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            actor = session.get_one(User, stock_db.actor_id)
            actor.is_superuser = False
            session.commit()
            with pytest.raises(OperationError, match="spoolman_permission_denied"):
                stock.evaluate(session, stock_db.actor, stock_db.candidate, observation)

    @pytest.mark.asyncio
    async def test_old_target_cannot_use_same_number_after_switch(
        self, stock_db: StockDatabase
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            config = session.get_one(SystemConfig, 1)
            config.spoolman_base_url = "http://replacement.test"
            session.commit()
            with pytest.raises(OperationError, match="spool_selection_target_changed"):
                stock.evaluate(session, stock_db.actor, stock_db.candidate, observation)

    @pytest.mark.asyncio
    async def test_legacy_bound_job_requires_review(self, stock_db: StockDatabase):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            job = build_print_job(
                session,
                session.get_one(File, stock_db.file_id),
                requested_by=stock_db.actor_id,
            )
            print_spools.stage_plan(
                session,
                job,
                PLAN,
                selection_target=print_spools.VerifiedSpoolTarget(stock_db.target),
            )
            session.commit()
            decision = stock.stage_claim(session, stock_db.actor, job, observation)
            session.commit()
            assert job.id is not None and stock.is_held(session, job.id)
        assert decision.reason == stock.StockReason.REVIEW_REQUIRED

    @pytest.mark.asyncio
    async def test_definite_no_start_releases_frozen_capacity(
        self, stock_db: StockDatabase
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            job, granted = admit(session, stock_db, observation, direct=True)
            assert granted.granted
            stock.stage_no_start(session, job)
            session.commit()
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, observation
            )
        assert decision.granted
        assert decision.balances[0].reserved_g == Decimal(0)

    @pytest.mark.asyncio
    async def test_replaces_only_planned_spools(self, stock_db: StockDatabase):
        with Session(stock_db.engine) as session:
            job = build_print_job(session, session.get_one(File, stock_db.file_id))
            assert job.id is not None
            target = print_spools.VerifiedSpoolTarget(stock_db.target)
            print_spools.stage_plan(session, job, PLAN, selection_target=target)
            report = print_spools.ReportedSpool(
                "spoolman", print_spools.SpoolSnapshot(99, None, None)
            )
            print_spools.stage_reports(session, {job.id: [report]})
            replacement = print_spools.plan_from_legacy(8, "Backup", 42)
            print_spools.replace_plan(
                session, job, replacement, selection_target=target
            )
            session.commit()
            plans = print_spools.spools_for_jobs(session, [job.id])[job.id]
        assert plans.planned == replacement
        assert plans.reported == (report,)

    @pytest.mark.asyncio
    async def test_older_observation_cannot_replace_newer_weight(
        self, stock_db: StockDatabase, monkeypatch
    ):
        from asyncio import Event, create_task, wait_for

        started = Event()
        release = Event()

        async def handle(request: httpx.Request) -> httpx.Response:
            if not started.is_set():
                started.set()
                await release.wait()
                return httpx.Response(200, json=[roll(7, 100)])
            return httpx.Response(200, json=[roll(7, 50)])

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            monkeypatch.setattr(spoolman, "get_http_client", lambda: client)
            delayed = create_task(stock.observe(stock_db.actor, stock_db.target))
            await wait_for(started.wait(), timeout=10)
            fresh = await stock.observe(stock_db.actor, stock_db.target)
            release.set()
            stale = await delayed
        with Session(stock_db.engine) as session:
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, stale
            )
            assert decision.reason == stock.StockReason.OBSERVATION_STALE
            current = stock.evaluate(session, stock_db.actor, stock_db.candidate, fresh)
            assert current.shortages[0].missing_g == Decimal(10)

    @pytest.mark.asyncio
    async def test_stale_margin_edit_keeps_saved_value(self, stock_db: StockDatabase):
        with Session(stock_db.engine) as session:
            saved = stock.stage_margin(
                session, stock_db.actor, Decimal("1.234567890123"), expected_version=1
            )
            session.commit()
            with pytest.raises(OperationError, match="edit_conflict"):
                stock.stage_margin(
                    session, stock_db.actor, Decimal(2), expected_version=1
                )
            session.rollback()
            assert stock.read_margin(session) == saved

    @pytest.mark.asyncio
    async def test_review_only_fences_the_matching_production_attempt(
        self,
        stock_db: StockDatabase,
    ):
        from app.core.time import utcnow
        from app.modules.printing import production_attempts

        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            job, granted = admit(session, stock_db, observation, direct=True)
            assert granted.granted
            assert stock.stage_start(session, stock_db.actor, job, observation).granted
            job.state = PrintJobState.COMPLETED
            job.finished_at = utcnow().replace(tzinfo=None)
            production = production_attempts.record(session, job, observed=True)
            session.flush()
            assert production is not None and production.id is not None
            original_production_id = production.id
            stock.stage_terminal(session, job)
            stock.stage_terminal(
                session, job, production_attempt_id=original_production_id
            )
            session.commit()
            (item,) = stock.read_accounting(session, stock_db.actor)
            assert item.production_attempt_id == original_production_id
            stock.stage_accounting_review(
                session,
                stock_db.actor,
                item.attempt_id,
                expected_version=item.version,
                resolutions={7: SpoolConsumptionResolution.ALREADY_ACCOUNTED},
            )
            assert stock.accounting_resolved(session, job)

            production_attempts.retire_for_retry(session, job)
            job.dispatch_attempts += 1
            next_run = production_attempts.record(session, job, observed=True)
            session.flush()
            assert next_run is not None and next_run.id != original_production_id
            assert not stock.accounting_resolved(session, job)
            with pytest.raises(OperationError, match="stock_attempt_mismatch"):
                stock.stage_terminal(
                    session, job, production_attempt_id=original_production_id
                )

    @pytest.mark.parametrize(
        "stock_db",
        ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)],
        indirect=True,
    )
    @pytest.mark.asyncio
    async def test_only_one_shared_roll_start_crosses_the_command_fence(
        self,
        stock_db: StockDatabase,
    ):
        stock_db.inventory[0] = roll(7, 120)
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            first, first_decision = admit(
                session,
                stock_db,
                observation,
                direct=True,
                printer=build_printer(session),
            )
            second, second_decision = admit(
                session,
                stock_db,
                observation,
                direct=True,
                printer=build_printer(session),
            )
            assert first_decision.granted and second_decision.granted
            assert first.id is not None and second.id is not None
            ids = first.id, second.id
        start = Barrier(2)

        def send(job_id: int) -> bool:
            with Session(stock_db.engine) as session:
                start.wait(timeout=10)
                begin_write(session, immediate=True)
                job = session.exec(
                    select(PrintJob).where(PrintJob.id == job_id).with_for_update()
                ).one()
                granted = stock.stage_start(
                    session, stock_db.actor, job, observation
                ).granted
                session.commit()
                return granted

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(send, job_id) for job_id in ids]
            assert sorted(result.result(timeout=20) for result in results) == [
                False,
                True,
            ]

    @pytest.mark.asyncio
    async def test_exact_container_plate_demand_uses_selected_tools(
        self,
        stock_db: StockDatabase,
    ):
        from tests.factories.stock_reservations import build_sliced_demand

        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(
                session, build_model(session), filename="multipart.gcode.3mf"
            )
            assert artifact.id is not None
            build_sliced_demand(session, artifact, 1, {0: 160})
            build_sliced_demand(session, artifact, 2, {0: 60})
            selected = stock.StockCandidate(artifact.id, 2, PLAN, stock_db.target)
            decision = stock.evaluate(session, stock_db.actor, selected, observation)
        assert decision.granted
        assert decision.required_g == {7: Decimal(60)}

    @pytest.mark.asyncio
    async def test_tools_assigned_to_one_roll_are_added(self, stock_db: StockDatabase):
        from tests.factories.stock_reservations import build_sliced_demand

        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(
                session, build_model(session), filename="aliases.gcode.3mf"
            )
            assert artifact.id is not None
            build_sliced_demand(session, artifact, 1, {0: 60, 1: 60})
            plan = tuple(
                print_spools.PlannedSpool(tool, PLAN[0].spool) for tool in range(2)
            )
            decision = stock.evaluate(
                session,
                stock_db.actor,
                stock.StockCandidate(artifact.id, 1, plan, stock_db.target),
                observation,
            )
        assert decision.reason == stock.StockReason.SHORTAGE
        assert decision.shortages[0].required_g == Decimal(120)

    @pytest.mark.parametrize("unknown_weight", [None, 0, -1, float("inf")])
    @pytest.mark.asyncio
    async def test_incomplete_plate_preserves_known_roll_demand(
        self, stock_db: StockDatabase, unknown_weight
    ):
        from tests.factories.stock_reservations import build_sliced_demand

        stock_db.inventory.append(roll(8, 100))
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(
                session, build_model(session), filename="incomplete.gcode.3mf"
            )
            assert artifact.id is not None
            build_sliced_demand(session, artifact, 1, {0: unknown_weight, 1: 15})
            plan = (
                print_spools.PlannedSpool(0, PLAN[0].spool),
                print_spools.PlannedSpool(1, print_spools.SpoolSnapshot(8, None, 42)),
            )
            decision = stock.evaluate(
                session,
                stock_db.actor,
                stock.StockCandidate(artifact.id, 1, plan, stock_db.target),
                observation,
            )
        assert decision.reason == stock.StockReason.DEMAND_UNKNOWN
        assert decision.required_g == {8: Decimal(15)}

    @pytest.mark.asyncio
    async def test_multitool_plain_gcode_cannot_grant_from_aggregate_estimate(
        self,
        stock_db: StockDatabase,
    ):
        from tests.factories.stock_reservations import build_plain_tool

        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = session.get_one(File, stock_db.file_id)
            build_plain_tool(session, artifact, 0)
            build_plain_tool(session, artifact, 1)
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, observation
            )
        assert decision.reason == stock.StockReason.DEMAND_UNKNOWN
        assert decision.required_g == {}

    @pytest.mark.asyncio
    async def test_short_roll_denies_every_grant_on_plate(
        self, stock_db: StockDatabase
    ):
        from tests.factories.stock_reservations import build_sliced_demand

        stock_db.inventory.append(roll(8, 40))
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(
                session, build_model(session), filename="short.gcode.3mf"
            )
            assert artifact.id is not None
            build_sliced_demand(session, artifact, 1, {0: 60, 1: 60})
            plan = (
                print_spools.PlannedSpool(0, PLAN[0].spool),
                print_spools.PlannedSpool(1, print_spools.SpoolSnapshot(8, None, 42)),
            )
            first = build_print_job(session, artifact, plate_index=1, queue_position=1)
            print_spools.stage_plan(
                session,
                first,
                plan,
                selection_target=print_spools.VerifiedSpoolTarget(stock_db.target),
            )
            refusal = stock.stage_admission(
                session,
                stock_db.actor,
                first,
                stock.StockCandidate(artifact.id, 1, plan, stock_db.target),
                observation,
            )
            session.commit()
            assert refusal.reason == stock.StockReason.SHORTAGE
            second = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, observation
            )
            assert second.granted
            assert second.balances[0].reserved_g == Decimal(0)

    @pytest.mark.asyncio
    async def test_applied_receipt_releases_without_deducting_again(
        self,
        stock_db: StockDatabase,
    ):
        from app.core.time import utcnow
        from app.db.models.spool_consumption import (
            SpoolConsumptionReason,
            SpoolConsumptionState,
        )
        from tests.factories.ops import build_spool_consumption_receipt

        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            printer = build_printer(session)
            job, granted = admit(
                session, stock_db, observation, direct=True, printer=printer
            )
            assert printer.id is not None and job.id is not None and granted.granted
            assert stock.stage_start(session, stock_db.actor, job, observation).granted
            receipt = build_spool_consumption_receipt(
                session,
                printer.id,
                finished_at=utcnow(),
                spool_id=7,
                print_job_ref=job.id,
                print_job_id=job.id,
                spool_selection_target=stock_db.target,
            )
            stock.stage_terminal(session, job, receipt_id=receipt.id)
            session.commit()
            stock_db.inventory[0] = roll(7, 70)
            sampled_during_accounting = await stock.observe(
                stock_db.actor, stock_db.target
            )
            stock.stage_accounting_change(session, stock_db.target, 7)
            receipt.state = SpoolConsumptionState.APPLIED
            receipt.reason = SpoolConsumptionReason.APPLIED
            session.commit()
            stale = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, sampled_during_accounting
            )
            assert stale.reason == stock.StockReason.OBSERVATION_STALE
            session.rollback()
            refreshed = await stock.observe(stock_db.actor, stock_db.target)
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, refreshed
            )
        assert decision.granted
        assert decision.balances[0].free_g == Decimal(70)

    @pytest.mark.asyncio
    async def test_identical_current_sample_allows_independent_pending_decisions(
        self,
        stock_db: StockDatabase,
    ):
        original = await stock.observe(stock_db.actor, stock_db.target)
        await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, original
            )
        assert decision.granted

    @pytest.mark.asyncio
    async def test_legacy_active_plan_blocks_stock_until_accounted(
        self, stock_db: StockDatabase
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            legacy = build_print_job(
                session,
                session.get_one(File, stock_db.file_id),
                state=PrintJobState.PRINTING,
            )
            print_spools.stage_plan(
                session,
                legacy,
                PLAN,
                selection_target=print_spools.VerifiedSpoolTarget(stock_db.target),
            )
            session.commit()
            decision = stock.evaluate(
                session, stock_db.actor, stock_db.candidate, observation
            )
        assert decision.reason == stock.StockReason.ACCOUNTING_PENDING
        assert decision.balances[0].free_g is None

    @pytest.mark.asyncio
    async def test_plain_estimate_without_tool_evidence_requires_review(
        self,
        stock_db: StockDatabase,
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(
                session,
                build_model(session),
                filename="unverified.gcode",
                metadata={"filament_weight_g": 60},
            )
            candidate = stock.StockCandidate(artifact.id, None, PLAN, stock_db.target)
            decision = stock.evaluate(session, stock_db.actor, candidate, observation)

        assert decision.reason == stock.StockReason.DEMAND_UNKNOWN
        assert decision.required_g == {}

    @pytest.mark.asyncio
    async def test_batch_preview_respects_candidate_priority(
        self, stock_db: StockDatabase
    ):
        from dataclasses import replace

        from app.db.models import JobPriority

        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            _, previous = admit(session, stock_db, observation, direct=False)
            assert previous.granted
            rush = replace(stock_db.candidate, priority=JobPriority.RUSH)
            decisions = stock.evaluate_batch(
                session, stock_db.actor, rush, observation, quantity=2
            )
        assert decisions[0].granted
        assert decisions[1].shortages[0].missing_g == Decimal(20)

    @pytest.mark.asyncio
    async def test_whole_print_demand_uses_published_plain_proof(
        self, stock_db: StockDatabase
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(session, build_model(session), filename="whole.gcode")
            build_plain_demand(session, artifact, 6.8)
            candidate = stock.StockCandidate(artifact.id, None, PLAN, stock_db.target)
            decision = stock.evaluate(session, stock_db.actor, candidate, observation)

        assert decision.granted
        assert decision.required_g == {7: Decimal("6.8")}

    @pytest.mark.asyncio
    async def test_scalar_metadata_without_source_proof_stays_unknown(
        self,
        stock_db: StockDatabase,
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(
                session,
                build_model(session),
                filename="aggregate.gcode",
                metadata={"filament_weight_g": 60, "material_type": "PLA"},
            )
            candidate = stock.StockCandidate(artifact.id, None, PLAN, stock_db.target)
            decision = stock.evaluate(session, stock_db.actor, candidate, observation)

        assert decision.reason == stock.StockReason.DEMAND_UNKNOWN
        assert decision.required_g == {}

    @pytest.mark.asyncio
    async def test_plain_proof_for_previous_source_stays_unknown(
        self, stock_db: StockDatabase
    ):
        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(
                session, build_model(session), filename="changed.gcode"
            )
            build_plain_demand(session, artifact, 60)
            artifact.sha256 = "9" * 64
            session.add(artifact)
            session.commit()
            candidate = stock.StockCandidate(artifact.id, None, PLAN, stock_db.target)

            decision = stock.evaluate(session, stock_db.actor, candidate, observation)

        assert decision.reason == stock.StockReason.DEMAND_UNKNOWN
        assert decision.required_g == {}

    @pytest.mark.asyncio
    async def test_incomplete_plain_material_row_preserves_color(
        self, stock_db: StockDatabase
    ):
        from app.db.models import ArtifactMaterialRequirement

        observation = await stock.observe(stock_db.actor, stock_db.target)
        with Session(stock_db.engine) as session:
            artifact = build_file(session, build_model(session), filename="color.gcode")
            build_plain_demand(session, artifact, 60)
            session.add(
                ArtifactMaterialRequirement(
                    file_id=artifact.id, tool_index=0, color_hex="#FF0000"
                )
            )
            session.commit()
            candidate = stock.StockCandidate(artifact.id, None, PLAN, stock_db.target)

            decision = stock.evaluate(session, stock_db.actor, candidate, observation)

        assert decision.reason == stock.StockReason.SELECTION_CHANGED
        assert decision.required_g == {7: Decimal(60)}
