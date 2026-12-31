"""Queueing N copies of one artifact across the fleet, as one unit.

A batch is the operator asking for ten of something, and the two properties that
make it useful are both easy to get wrong. It has to be atomic — a batch that
half-created leaves copies queued that no batch owns, so cancelling the batch
leaves prints running — and it has to *spread*, because stacking ten copies on
one printer is what the operator was avoiding by asking for a batch instead of
ten jobs.

The refusals are the same set the single-job path has, and they are here rather
than only there because a batch is the bulk entry point: a quantity limit that
only guarded single enqueues would let one request create ten thousand jobs.
Binary G-code gets its own refusal because it parses and looks printable and
then cannot be streamed to any provider.

A material mismatch refuses too, and that is deliberate for a batch above all:
ten copies on the wrong filament is ten wasted spools, so the operator confirms
once, explicitly, rather than being asked per copy.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import Engine, event
from sqlmodel import Session, create_engine, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.db.migrate import run_migrations
from app.db.models import (
    CollectionRole,
    CompatibilityPolicy,
    File,
    FileType,
    JobPriority,
    PrintBatch,
    Printer,
    PrinterStatus,
    PrintJob,
    PrintJobSpool,
    PrintJobState,
    RoutingStrategy,
    SpoolReservationPlan,
    User,
)
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.identity.auth import invalidate_user_sessions
from app.modules.printing import (
    fleet,
    fleet_summary,
    print_spools,
    reservation_review,
    spoolman,
    spoolman_editing,
)
from app.modules.printing import spool_reservations as stock
from app.modules.printing.plate_reading import PlateReading
from app.schemas.fleet import BatchCreate, FleetSummary
from tests._statements import StatementLog
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_system_config,
    build_user,
    grant_collection_role,
    grant_printer_role,
)
from tests.factories.printable import build_free_printer
from tests.factories.stock_reservations import build_plain_demand
from tests.integration.modules.printing.fleet.conftest import (
    evidence_for,
    load_manual_state,
)


class TestRepeatedBatchRequest:
    def test_a_request_racing_itself_creates_one_batch(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both copies of the request looked before either had written."""
        build_printer(db_session, status=PrinterStatus.READY)
        payload = BatchCreate(
            file_id=int(artifact.id), quantity=2, strategy="least_busy"
        )
        request = UUID(int=1)
        winner, winning_jobs = fleet.create_batch(
            db_session, payload, operator, request_id=request
        )
        winner_id, job_ids = winner.id, [job.id for job in winning_jobs]
        replay = fleet.batch_replay
        answers = iter([lambda *_args: None, replay])
        monkeypatch.setattr(fleet, "batch_replay", lambda *args: next(answers)(*args))

        batch, jobs = fleet.create_batch(
            db_session, payload, operator, request_id=request
        )

        assert batch.id == winner_id
        assert [job.id for job in jobs] == job_ids
        assert len(db_session.exec(select(PrintBatch)).all()) == 1


class TestCreateBatch:
    def test_spreads_the_copies_across_the_fleet(
        self, db_session: Session, operator: User, artifact: File
    ) -> None:
        for index in range(2):
            build_printer(
                db_session,
                name=f"Batch {index}",
                moonraker_url=f"http://batch-{index}",
                status=PrinterStatus.READY,
            )

        _batch, jobs = fleet.create_batch(
            db_session,
            BatchCreate(file_id=int(artifact.id), quantity=2, strategy="least_busy"),
            operator,
        )

        # Stacking both copies on one printer is exactly what asking for a batch
        # instead of two jobs was meant to avoid.
        assert len({job.printer_id for job in jobs}) == 2

    def test_numbers_the_copies_so_the_operator_can_tell_them_apart(
        self, db_session: Session, operator: User, artifact: File, printer: Printer
    ) -> None:
        batch, jobs = fleet.create_batch(
            db_session,
            BatchCreate(file_id=int(artifact.id), quantity=2, strategy="least_busy"),
            operator,
        )

        assert batch.quantity == 2
        assert [job.copy_index for job in jobs] == [1, 2]

    def test_shows_each_printers_next_job_in_the_fleet_summary(
        self, db_session: Session, operator: User, artifact: File
    ) -> None:
        for index in range(2):
            build_printer(
                db_session,
                name=f"Batch {index}",
                moonraker_url=f"http://batch-{index}",
                status=PrinterStatus.READY,
            )
        fleet.create_batch(
            db_session,
            BatchCreate(file_id=int(artifact.id), quantity=2, strategy="least_busy"),
            operator,
        )

        summary = FleetSummary(**fleet_summary.fleet_summary(db_session))

        # The spread is only visible to the operator through this view, so a
        # batch that queued correctly and reported nothing is still broken.
        assert {row.name for row in summary.printers} == {"Batch 0", "Batch 1"}
        assert all(row.next_job_id is not None for row in summary.printers)

    def test_refuses_a_batch_the_loaded_filament_cannot_print(
        self,
        db_session: Session,
        operator: User,
        printer: Printer,
        pla_artifact: File,
    ) -> None:
        load_manual_state(db_session, printer, operator, material="ABS")

        # Ten copies on the wrong filament is ten wasted spools, so the operator
        # confirms once and explicitly rather than per copy.
        with pytest.raises(
            fleet.FleetError, match="material_mismatch_confirmation_required"
        ):
            fleet.create_batch(
                db_session,
                BatchCreate(
                    file_id=int(pla_artifact.id),
                    quantity=1,
                    strategy=RoutingStrategy.MANUAL,
                    printer_id=int(printer.id),
                ),
                operator,
            )

    def test_reports_an_artifact_that_does_not_exist(
        self, db_session: Session, operator: User
    ) -> None:
        with pytest.raises(fleet.FleetError, match="file_not_found"):
            fleet.create_batch(
                db_session, BatchCreate(file_id=999_999, quantity=1), operator
            )

    def test_refuses_a_quantity_past_the_limit(
        self, db_session: Session, operator: User, artifact: File
    ) -> None:
        # A batch is the bulk entry point: without a cap here one request could
        # create ten thousand jobs.
        with pytest.raises(fleet.FleetError, match="batch_quantity_exceeds_limit"):
            fleet.create_batch(
                db_session,
                BatchCreate(file_id=int(artifact.id), quantity=101),
                operator,
            )

    def test_every_copy_goes_to_a_printer_of_that_machine(
        self,
        db_session: Session,
        operator: User,
        mk4: Printer,
        voron: Printer,
        voron_gcode: File,
    ) -> None:
        second = build_free_printer(db_session, "Second Voron", machine="voron  2.4")

        _batch, jobs = fleet.create_batch(
            db_session,
            BatchCreate(file_id=voron_gcode.id, quantity=6, strategy="least_busy"),
            operator,
        )

        assert Counter(job.printer_id for job in jobs) == {voron.id: 3, second.id: 3}

    def test_one_answer_covers_every_copy(
        self, db_session: Session, operator: User, mk4: Printer, voron_gcode: File
    ) -> None:
        request = {
            "file_id": voron_gcode.id,
            "quantity": 2,
            "strategy": "manual",
            "printer_id": mk4.id,
            "compatibility_policy": CompatibilityPolicy.ALLOW_MISMATCH,
        }
        with pytest.raises(
            fleet.FleetError, match="material_mismatch_confirmation_required"
        ):
            fleet.create_batch(db_session, BatchCreate(**request), operator)

        evidence = evidence_for(db_session, voron_gcode, mk4)
        _batch, jobs = fleet.create_batch(
            db_session,
            BatchCreate(**request, compatibility_confirmation=evidence),
            operator,
        )

        saved = stock.saved_confirmations(db_session, {int(job.id) for job in jobs})
        assert [job.blocked_reason for job in jobs] == [None, None]
        assert list(saved.values()) == [evidence, evidence]

    def test_refuses_a_file_that_is_not_gcode(
        self, db_session: Session, operator: User, artifact: File
    ) -> None:
        artifact.file_type = FileType.STL
        db_session.add(artifact)
        db_session.commit()

        with pytest.raises(fleet.FleetError, match="file_not_gcode"):
            fleet.create_batch(
                db_session, BatchCreate(file_id=int(artifact.id), quantity=1), operator
            )

    def test_blocks_binary_gcode_without_a_compatible_printer(
        self, db_session: Session, operator: User, artifact: File
    ) -> None:
        artifact.original_filename = "binary.bgcode"
        db_session.add(artifact)
        db_session.commit()
        build_printer(
            db_session,
            name="Text-only batch printer",
            moonraker_url="http://text-only-batch",
            status=PrinterStatus.READY,
        )

        _batch, jobs = fleet.create_batch(
            db_session, BatchCreate(file_id=int(artifact.id), quantity=1), operator
        )

        assert [job.blocked_reason for job in jobs] == ["no_format_compatible_printer"]

    @pytest.mark.parametrize(
        ("remaining", "refusal"),
        [
            pytest.param("printer", "collection_permission_denied", id="collection"),
            pytest.param("collection", "printer_permission_denied", id="printer"),
        ],
    )
    def test_refuses_access_lost_while_the_plate_was_read(
        self,
        db_session: Session,
        make_user,
        make_collection,
        make_model,
        make_file,
        printer: Printer,
        remaining: str,
        refusal: str,
    ) -> None:
        member = make_user()
        collection = make_collection()
        artifact = make_file(
            make_model(collection=collection), file_type=FileType.GCODE
        )
        grants = {
            "collection": lambda: grant_collection_role(
                db_session, member, collection, CollectionRole.EDIT
            ),
            "printer": lambda: grant_printer_role(db_session, member, printer),
        }
        grants[remaining]()

        with pytest.raises(OperationError, match=refusal):
            fleet.create_batch(
                db_session,
                BatchCreate(
                    file_id=int(artifact.id),
                    quantity=2,
                    strategy="manual",
                    printer_id=int(printer.id),
                ),
                member,
                plate=PlateReading(int(artifact.id), artifact.sha256, None),
            )

        assert db_session.exec(select(PrintJob)).all() == []


@dataclass(frozen=True)
class BoundBatch:
    engine: Engine
    actor: stock.StockActor
    target: str
    file_id: int
    printer_ids: tuple[int, int]
    weights: dict[int, int]
    requests: list[httpx.Request]

    def payload(self, quantity: int, *, printer_index: int = 0) -> BatchCreate:
        return BatchCreate(
            file_id=self.file_id,
            quantity=quantity,
            strategy=RoutingStrategy.MANUAL,
            printer_id=self.printer_ids[printer_index],
            spool_id=7,
            spool_selection_target=self.target,
        )

    async def observe(self) -> fleet.StockAdmission:
        with Session(self.engine) as session:
            admission = await fleet.observe_admission(
                session,
                session.get_one(User, self.actor.user_id),
                file_id=self.file_id,
                plate_index=None,
                plan=print_spools.plan_from_legacy(7, None, None),
                selection_target=self.target,
            )
        assert admission is not None
        return admission

    def create(
        self, session: Session, payload: BatchCreate, admission: fleet.StockAdmission
    ) -> list[PrintJob]:
        _, jobs = fleet.create_batch(
            session,
            payload,
            session.get_one(User, self.actor.user_id),
            stock=admission,
        )
        return jobs

    def seed_job(
        self,
        session: Session,
        admission: fleet.StockAdmission,
        *,
        demand: int,
        priority: JobPriority = JobPriority.NORMAL,
        position: int = 1,
        frozen: bool = False,
    ) -> int:
        artifact = a_gcode_artifact(session, f"Existing {demand} g print")
        build_plain_demand(session, artifact, demand)
        job = build_print_job(
            session,
            artifact,
            printer=session.get_one(Printer, self.printer_ids[1]),
            requested_by=self.actor.user_id,
            priority=priority,
            queue_position=position,
            state=PrintJobState.UPLOADING if frozen else PrintJobState.QUEUED,
        )
        assert artifact.id is not None and job.id is not None
        plan = print_spools.plan_from_legacy(7, None, None)
        stock.lock_stock(session)
        print_spools.stage_plan(
            session,
            job,
            plan,
            selection_target=print_spools.VerifiedSpoolTarget(self.target),
        )
        decision = stock.stage_admission(
            session,
            self.actor,
            job,
            stock.StockCandidate(artifact.id, None, plan, self.target),
            admission.observation,
            direct=frozen,
        )
        assert decision.granted
        session.commit()
        return job.id


@pytest_asyncio.fixture
async def bound_batch(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[BoundBatch]:
    url = (
        fresh_postgres_database("batch_admission")
        if getattr(request, "param", "sqlite") == "postgres"
        else f"sqlite:///{tmp_path / 'batch.sqlite'}"
    )
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _set_sqlite_pragmas)
    previous_factory = get_session_factory()
    override_session_factory(SQLiteSessionFactory(engine))
    weights = {7: 100, 8: 100}
    requests: list[httpx.Request] = []

    def list_spools(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.path == "/api/v1/spool"
        requests.append(request)
        return httpx.Response(
            200,
            json=[
                {
                    "id": spool_id,
                    "location": f"Shelf {spool_id}",
                    "remaining_weight": weight,
                    "filament": {"id": 42, "material": "PLA", "color_hex": "000000"},
                }
                for spool_id, weight in weights.items()
            ],
        )

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(list_spools)
        ) as client:
            monkeypatch.setattr(spoolman, "get_http_client", lambda: client)
            with Session(engine) as session:
                operator = build_user(session, superuser=True)
                build_system_config(
                    session,
                    spoolman_enabled=True,
                    spoolman_base_url="http://spool.test",
                )
                artifact = a_gcode_artifact(session)
                build_plain_demand(session, artifact, 60)
                printer = build_printer(session, name="Batch printer")
                other = build_printer(session, name="Competing printer")
                edit, config = spoolman_editing.read(session)
                target = spoolman_editing.inventory_target(edit, config)
                assert target is not None and operator.id is not None
                assert artifact.id is not None and printer.id is not None
                assert other.id is not None
                environment = BoundBatch(
                    engine,
                    stock.StockActor(operator.id, operator.auth_version),
                    target,
                    artifact.id,
                    (printer.id, other.id),
                    weights,
                    requests,
                )
            yield environment
    finally:
        override_session_factory(previous_factory)
        engine.dispose()


class TestBoundBatchAdmission:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("quantity", [1, 10, settings.fleet_batch_max_quantity])
    async def test_loads_stock_queue_once(
        self, bound_batch: BoundBatch, sql_statements: StatementLog, quantity: int
    ) -> None:
        admission = await bound_batch.observe()
        with Session(bound_batch.engine) as session:
            bound_batch.seed_job(session, admission, demand=20)
            with sql_statements.recording():
                jobs = bound_batch.create(
                    session, bound_batch.payload(quantity), admission
                )
            assert [job.copy_index for job in jobs] == list(range(1, quantity + 1))
            assert all(job.spool_filament_id == 42 for job in jobs)
            assert [stock.is_held(session, int(job.id)) for job in jobs] == (
                [False] + [True] * (quantity - 1)
            )
        assert len(bound_batch.requests) == 1
        reads = [
            " ".join(statement.sql.split())
            for statement in sql_statements.statements
            if statement.sql.startswith("SELECT")
        ]
        for source in (
            "LEFT OUTER JOIN spool_reservation_plans",
            "FROM spool_reservation_attempts LEFT OUTER JOIN spool_consumption_receipts",
            "FROM spool_reservation_fences",
            "FROM print_job_spools WHERE print_job_spools.print_job_id IN",
        ):
            assert sum(source in read for read in reads) == 1, source

    @pytest.mark.asyncio
    async def test_admits_copies_in_fleet_order(self, bound_batch: BoundBatch) -> None:
        bound_batch.weights[7] = 170
        admission = await bound_batch.observe()
        with Session(bound_batch.engine) as session:
            bound_batch.seed_job(session, admission, demand=20, frozen=True)
            ahead = bound_batch.seed_job(session, admission, demand=40, position=2)
            behind = bound_batch.seed_job(
                session, admission, demand=30, priority=JobPriority.LOW, position=1
            )
            first, second = bound_batch.create(
                session, bound_batch.payload(2), admission
            )
            assert first.id is not None and second.id is not None
            decisions = stock.read_queue(
                session,
                bound_batch.actor,
                admission.observation,
                job_ids={ahead, behind, first.id, second.id},
            )
            assert decisions[ahead].granted
            assert decisions[first.id].granted
            (shortage,) = decisions[second.id].shortages
            assert shortage.balance.reserved_g == Decimal(120)
            assert shortage.missing_g == Decimal(10)
            assert stock.is_held(session, second.id)
            assert decisions[behind].granted

    @pytest.mark.asyncio
    async def test_refuses_revoked_authority(self, bound_batch: BoundBatch) -> None:
        admission = await bound_batch.observe()
        with Session(bound_batch.engine) as session:
            invalidate_user_sessions(
                session, session.get_one(User, bound_batch.actor.user_id)
            )
            session.commit()
            with pytest.raises(
                OperationError, match="spoolman_permission_denied"
            ) as error:
                bound_batch.create(session, bound_batch.payload(2), admission)
            assert error.value.kind is ErrorKind.FORBIDDEN
        with Session(bound_batch.engine) as session:
            assert session.exec(select(PrintBatch)).first() is None

    @pytest.mark.asyncio
    async def test_rolls_back_partial_admission(self, bound_batch: BoundBatch) -> None:
        admission = await bound_batch.observe()
        with Session(bound_batch.engine) as session:
            _, jobs = fleet.create_batch(
                session,
                bound_batch.payload(2),
                session.get_one(User, bound_batch.actor.user_id),
                commit=False,
                stock=admission,
            )
            assert jobs[1].id is not None and stock.is_held(session, jobs[1].id)
            session.rollback()
        with Session(bound_batch.engine) as session:
            assert session.exec(select(PrintBatch)).first() is None
            assert session.exec(select(PrintJob)).first() is None
            assert session.exec(select(PrintJobSpool)).first() is None
            assert session.exec(select(SpoolReservationPlan)).first() is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bound_batch",
        ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)],
        indirect=True,
    )
    async def test_serializes_batches_competing_for_one_roll(
        self, bound_batch: BoundBatch
    ) -> None:
        admission = await bound_batch.observe()
        start = Barrier(2)

        def enqueue(printer_index: int) -> list[int]:
            with Session(bound_batch.engine) as session:
                start.wait(timeout=10)
                jobs = bound_batch.create(
                    session,
                    bound_batch.payload(2, printer_index=printer_index),
                    admission,
                )
                return [int(job.id) for job in jobs]

        with ThreadPoolExecutor(max_workers=2) as pool:
            submissions = [pool.submit(enqueue, index) for index in range(2)]
            copies = [submission.result(timeout=20) for submission in submissions]
        with Session(bound_batch.engine) as session:
            holds = [
                [stock.is_held(session, job_id) for job_id in group] for group in copies
            ]
        assert sorted(holds) == [[False, True], [True, True]]


class TestBatchReservationReview:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("focus_shortage", [False, True])
    async def test_projects_stock_queue_once(
        self,
        bound_batch: BoundBatch,
        sql_statements: StatementLog,
        focus_shortage: bool,
    ) -> None:
        bound_batch.weights[7] = 170
        admission = await bound_batch.observe()
        with Session(bound_batch.engine) as session:
            bound_batch.seed_job(session, admission, demand=20, frozen=True)
            bound_batch.seed_job(session, admission, demand=40)
            bound_batch.seed_job(
                session, admission, demand=30, priority=JobPriority.LOW, position=1
            )
            first, shortage = bound_batch.create(
                session, bound_batch.payload(2), admission
            )
            first_id = first.id
            shortage_id = shortage.id
            with sql_statements.recording():
                review = await reservation_review.queue_review(
                    session,
                    bound_batch.actor,
                    job_id=shortage_id if focus_shortage else None,
                    printer_id=bound_batch.printer_ids[0],
                    limit=1,
                    offset=0,
                )
        (row,) = review.jobs
        assert row.job_id == (shortage_id if focus_shortage else first_id)
        assert review.first_shortage is not None
        assert review.first_shortage.job_id == shortage_id
        (roll,) = review.first_shortage.rolls
        assert roll.stock.pending_g == Decimal(120)
        assert roll.shortage_g == Decimal(10)
        assert [replacement.spool_id for replacement in roll.replacements] == [8]
        if focus_shortage:
            assert review.first_shortage.rolls == row.rolls
        (balance,) = review.spools
        assert balance.pending_g == Decimal(150)
        assert balance.free_g == Decimal(20)
        assert (
            sum(
                "LEFT OUTER JOIN spool_reservation_plans" in statement.sql
                for statement in sql_statements.statements
            )
            == 1
        )
