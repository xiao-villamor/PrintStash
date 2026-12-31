"""Stock admission against PostgreSQL row, foreign-key and trigger locks."""

import asyncio
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from queue import Queue
from threading import Event
from time import monotonic
from typing import Any

import pytest
from printstash_core.printers import StartRefusal
from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, col, create_engine, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import (
    DispatchResolution,
    FeedHoldReason,
    File,
    FileType,
    JobPriority,
    Printer,
    PrinterDispatchLease,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
    SpoolReservationAttempt,
    SpoolReservationPlan,
    StockAttemptState,
    StockReason,
    User,
)
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.printing import (
    dispatch,
    dispatch_leases,
    fleet,
    printer_jobs,
    reservation_review,
    spoolman,
    spoolman_editing,
)
from app.modules.printing import spool_reservations as stock
from app.modules.printing.dispatch_readiness import StartRefused
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import TransferReceipt
from app.modules.printing.printer_provider import MoonrakerProvider
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.modules.storage.storage_backend.runtime import get_backend
from app.runtime.realtime import InProcessBus
from app.schemas.editing import EditPrecondition
from app.schemas.fleet import BatchCreate, QueueJobCreate, QueueJobUpdate
from app.schemas.printers import SendToPrinter
from app.schemas.spool_reservations import (
    ReselectHeldPlan,
    SaveMargin,
    VerifiedReplacementSpool,
)
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_material_slot,
    build_metadata,
    build_model,
    build_print_job,
    build_printer,
    build_stored_file,
    build_system_config,
    build_user,
)
from tests.factories.stock_reservations import build_plain_demand
from tests.fakes.printer_hub import ready_printer


@dataclass(frozen=True)
class Admission:
    engine: Engine
    storage: StorageBackend
    file_id: int
    printers: tuple[int, int]
    admins: tuple[stock.StockActor, stock.StockActor]
    target: str
    epoch: str

    def send(
        self, session: Session, printer: int, *, start_print: bool = True
    ) -> int | str:
        try:
            job = asyncio.run(
                dispatch.send_to_printer(
                    printer,
                    SendToPrinter(
                        file_id=self.file_id,
                        start_print=start_print,
                        spool_id=7,
                        spool_filament_id=42,
                        spool_selection_target=self.target,
                    ),
                    session.get_one(User, self.admins[0].user_id),
                    session,
                    provider_builder=MoonrakerProvider.build,
                    backend_provider=lambda: self.storage,
                )
            )
        except OperationError as exc:
            return exc.code
        return job.id

    def enqueue(self, session: Session, actor_index: int, printer: int) -> int:
        actor = session.get_one(User, self.admins[actor_index].user_id)
        payload = QueueJobCreate(
            file_id=self.file_id,
            printer_id=printer,
            spool_id=7,
            spool_filament_id=42,
            spool_selection_target=self.target,
        )
        observation = asyncio.run(
            fleet.observe_admission(
                session,
                actor,
                file_id=self.file_id,
                plate_index=None,
                plan=payload.requested_plan(),
                selection_target=self.target,
            )
        )
        job = fleet.enqueue_job(session, payload, actor, stock=observation)
        assert job.id is not None
        return job.id

    def margin(self, session: Session) -> Decimal:
        return reservation_review.save_margin(
            session,
            self.admins[0],
            SaveMargin(margin_g=Decimal(5)),
            EditPrecondition(if_match=f'"spool-reservation-margin-e{self.epoch}-v1"'),
        ).margin_g

    def batch(self, session: Session) -> list[int | None]:
        _, jobs = fleet.create_batch(
            session,
            BatchCreate(
                file_id=self.file_id,
                quantity=2,
                strategy=RoutingStrategy.LEAST_BUSY,
            ),
            session.get_one(User, self.admins[0].user_id),
        )
        return [job.spool_id for job in jobs]


@pytest.fixture
def admission(local_storage, monkeypatch) -> Iterator[Admission]:
    url = fresh_postgres_database("stock_admission_order")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    storage = get_backend()
    with Session(engine) as session:
        admin, other = (build_user(session, superuser=True) for _ in range(2))
        first, second = (build_printer(session) for _ in range(2))
        for printer, roll in ((first, 7), (second, 8)):
            build_material_slot(session, printer, spool_id=roll, spool_filament_id=42)
        artifact = build_stored_file(
            session,
            storage,
            build_model(session),
            filename="stock.gcode",
            file_type=FileType.GCODE,
            data=b"G28\n",
        )
        build_metadata(session, artifact, filament_weight_g=60, material_type="PLA")
        build_plain_demand(session, artifact, 60)
        build_system_config(
            session, spoolman_enabled=True, spoolman_base_url="http://stock.test"
        )
        edit, config = spoolman_editing.read(session)
        target = spoolman_editing.inventory_target(edit, config)
        assert target is not None
        assert artifact.id is not None
        assert first.id is not None and second.id is not None
        assert admin.id is not None and other.id is not None
        db = Admission(
            engine,
            storage,
            artifact.id,
            (first.id, second.id),
            (
                stock.StockActor(admin.id, admin.auth_version),
                stock.StockActor(other.id, other.auth_version),
            ),
            target,
            edit.edit_epoch,
        )

    async def inventory(_client):
        return [
            {
                "id": roll,
                "remaining_weight": 100,
                "location": "Rack",
                "filament": {"id": 42, "material": "PLA", "color_hex": "000000"},
            }
            for roll in (7, 8)
        ]

    async def capture_observations():
        return {actor: await stock.observe(actor, target) for actor in db.admins}

    async def ready(_provider, *, starting):
        return None

    async def transfer(_storage, _provider, artifact, _name, **_kwargs):
        return TransferReceipt(artifact.size_bytes, artifact.sha256)

    monkeypatch.setattr(spoolman.SpoolmanClient, "list_spools", inventory)

    previous = get_session_factory()
    override_session_factory(SQLiteSessionFactory(engine))
    try:
        observations = asyncio.run(capture_observations())

        async def observed(actor, selection_target):
            assert selection_target == target
            return observations[actor]

        monkeypatch.setattr(stock, "observe", observed)
        monkeypatch.setattr(dispatch, "require_ready_to_send", ready)
        monkeypatch.setattr(dispatch, "transfer_artifact", transfer)
        yield db
    finally:
        override_session_factory(previous)
        engine.dispose()


class _WriterFactory(SQLiteSessionFactory):
    """Keep the internal dispatch sessions on the PID observed by the third connection."""

    def __init__(self, owner: Session):
        self.owner = owner

    def session(self) -> Session:
        return Session(self.owner.get_bind())


class Gate:
    def __init__(self, matches: Callable[[str, Any], bool]):
        self.matches = matches
        self.reached = Event()
        self.resume = Event()

    def after_sql(self, _conn, _cursor, statement, params, _context, _many):
        if not self.reached.is_set() and self.matches(statement, params):
            self.reached.set()
            assert self.resume.wait(15), f"writer gate timed out after {statement}"


@dataclass(frozen=True)
class Writer:
    pid: int
    result: Future


@contextmanager
def _race(admission: Admission) -> Iterator[tuple[ThreadPoolExecutor, Connection]]:
    with (
        ThreadPoolExecutor(max_workers=2) as workers,
        admission.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as observer,
    ):
        observer.exec_driver_sql("SET statement_timeout = '5s'")
        yield workers, observer


def _start(
    workers: ThreadPoolExecutor,
    db: Admission,
    operation: Callable[[Session], Any],
    gate: Gate | None = None,
) -> Writer:
    pids: Queue[int] = Queue()

    def run():
        with db.engine.connect() as connection:
            connection.exec_driver_sql("SET deadlock_timeout = '4s'")
            connection.exec_driver_sql("SET statement_timeout = '16s'")
            pid = connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            connection.commit()
            if gate is not None:
                event.listen(connection, "after_cursor_execute", gate.after_sql)
            pids.put(pid)
            with Session(connection) as session:
                return operation(session)

    result = workers.submit(run)
    return Writer(pids.get(timeout=8), result)


def _blocked(
    observer: Connection,
    waiter: Writer,
    blocker: Writer,
    *,
    allow_completion: bool = False,
) -> str | None:
    deadline = monotonic() + 6
    interval = Event()
    last = None
    while monotonic() < deadline and not waiter.result.done():
        last = observer.execute(
            text(
                "SELECT pg_blocking_pids(pid), query FROM pg_stat_activity WHERE pid = :pid"
            ),
            {"pid": waiter.pid},
        ).one()
        if blocker.pid in last[0]:
            return last[1]
        interval.wait(0.01)
    if allow_completion and waiter.result.done():
        return None
    failure = waiter.result.exception() if waiter.result.done() else None
    pytest.fail(
        f"PID {waiter.pid} never waited for {blocker.pid}: {last!r}, {failure!r}"
    )


def _deadlock(first: Writer, second: Writer, statements: tuple[str, str]) -> None:
    errors = [writer.result.exception(timeout=18) for writer in (first, second)]
    victims = [
        error.orig
        for error in errors
        if isinstance(error, DBAPIError)
        and getattr(error.orig, "sqlstate", None) == "40P01"
    ]
    assert victims, (statements, errors)
    pytest.fail(
        f"PostgreSQL 40P01, observed wait statements {statements!r}: {victims[0]}"
    )


class TestStockAdmissionOrdering:
    @pytest.mark.parametrize("competitor", ["margin", "send", "enqueue"])
    def test_bound_admission_serializes_across_printers(
        self, admission: Admission, competitor: str
    ):
        gate = Gate(
            lambda sql, _: sql.startswith("INSERT INTO printer_dispatch_leases")
        )
        first_printer, second_printer = admission.printers
        operations = {
            "margin": admission.margin,
            "send": lambda session: admission.send(session, second_printer),
            "enqueue": lambda session: admission.enqueue(session, 1, second_printer),
        }
        with _race(admission) as (workers, observer):
            first = _start(
                workers, admission, lambda s: admission.send(s, first_printer), gate
            )
            try:
                assert gate.reached.wait(8), "send did not insert its lease"
                second = _start(workers, admission, operations[competitor])
                waited = _blocked(observer, second, first)
                gate.resume.set()
                assert waited is not None
                if "FROM system_config" not in waited:
                    if competitor == "margin":
                        assert "FROM users" in waited and "FOR UPDATE" in waited
                    else:
                        assert waited.startswith("INSERT INTO print_jobs")
                    reverse = _blocked(observer, first, second)
                    relation = "users" if competitor == "send" else "system_config"
                    assert reverse is not None
                    assert f"FROM {relation}" in reverse and "FOR UPDATE" in reverse
                    _deadlock(first, second, (waited, reverse))
                assert "FOR UPDATE" in waited
                winner = first.result.result(timeout=18)
                result = second.result.result(timeout=18)
            finally:
                gate.resume.set()

        assert isinstance(winner, int)
        with Session(admission.engine) as check:
            attempt = check.exec(select(SpoolReservationAttempt)).one()
            assert attempt.job_id == winner
            assert check.get_one(PrinterDispatchLease, first_printer).job_id == winner
            if competitor == "margin":
                assert result == Decimal(5)
                assert stock.read_margin(check).grams == Decimal(5)
            elif competitor == "send":
                assert result == "stock_shortage"
                assert check.get(PrinterDispatchLease, second_printer) is None
                assert check.exec(select(PrintJob.id)).all() == [winner]
            else:
                assert stock.is_held(check, result)


def _spool_revisions(session: Session) -> dict[int, int]:
    rows = session.execute(
        text(
            "SELECT subject_id, revision FROM analytics_changes WHERE fact_kind = 'spool'"
        )
    )
    return {spool_id: revision for spool_id, revision in rows}


class TestStockTransitionOrdering:
    def test_priority_edit_during_batched_routing(self, admission: Admission):
        with Session(admission.engine) as setup:
            printer = setup.get_one(Printer, admission.printers[0])
            printer.drain_mode = True
            setup.commit()
            ids: list[int] = []
            for position in (1, 2):
                job = build_print_job(
                    setup,
                    setup.get_one(File, admission.file_id),
                    printer=printer,
                    queue_position=position,
                    routing_strategy="manual",
                    requested_by=admission.admins[0].user_id,
                )
                assert job.id is not None
                ids.append(job.id)

        def edit(session: Session):
            return fleet.update_queue_job(
                session,
                ids[1],
                QueueJobUpdate(priority=JobPriority.RUSH),
                session.get_one(User, admission.admins[0].user_id),
            ).id

        def route(session: Session):
            override_session_factory(_WriterFactory(session))
            return printer_jobs._claim_next_sync()

        gate = Gate(lambda sql, _: "FROM print_jobs" in sql and "FOR UPDATE" in sql)
        with _race(admission) as (workers, observer):
            editor = _start(workers, admission, edit, gate)
            try:
                assert gate.reached.wait(8)
                scheduler = _start(workers, admission, route)
                waited = _blocked(observer, scheduler, editor)
                gate.resume.set()
                assert waited is not None
                if waited.startswith("UPDATE print_jobs"):
                    reverse = _blocked(observer, editor, scheduler)
                    assert reverse and reverse.startswith("UPDATE print_jobs")
                    _deadlock(editor, scheduler, (reverse, waited))
                assert "FROM print_jobs" in waited and "FOR UPDATE" in waited
                assert editor.result.result(timeout=18) == ids[1]
                assert scheduler.result.result(timeout=18) is None
            finally:
                gate.resume.set()
        with Session(admission.engine) as check:
            assert (
                check.get_one(PrintJob, ids[0]).blocked_reason == "printer_unavailable"
            )
            assert check.get_one(PrintJob, ids[1]).priority is JobPriority.RUSH

    def test_automatic_batch_finishes_before_reselection(self, admission: Admission):
        with Session(admission.engine) as setup:
            job_id = admission.enqueue(setup, 1, admission.printers[0])
            job = setup.get_one(PrintJob, job_id)
            job.printer_id = None
            plan = setup.get_one(SpoolReservationPlan, job_id)
            plan.hold_reason = StockReason.REVIEW_REQUIRED
            setup.commit()
            review = asyncio.run(
                reservation_review.queue_review(
                    setup,
                    admission.admins[1],
                    job_id=job_id,
                    printer_id=None,
                    limit=1,
                    offset=0,
                )
            )
            precondition = EditPrecondition(if_match=review.jobs[0].etag)
            before = _spool_revisions(setup)

        def reselect(session: Session):
            return asyncio.run(
                reservation_review.decide_held_plan(
                    session,
                    admission.admins[1],
                    job_id,
                    ReselectHeldPlan(
                        action="reselect",
                        spool_selection_target=admission.target,
                        spool_plan=[
                            VerifiedReplacementSpool(spool_id=8, spool_filament_id=42)
                        ],
                    ),
                    precondition,
                )
            )

        gate = Gate(
            lambda sql, params: (
                sql.startswith("UPDATE print_jobs") and params.get("spool_id") == 7
            )
        )
        with _race(admission) as (workers, observer):
            batch = _start(workers, admission, admission.batch, gate)
            try:
                assert gate.reached.wait(8), (
                    "batch did not write the first tracking spool"
                )
                edit = _start(workers, admission, reselect)
                statement = _blocked(observer, edit, batch)
                assert statement is not None
                assert (
                    statement.startswith("UPDATE print_jobs")
                    and "spool_id" in statement
                )
                gate.resume.set()
                assert batch.result.result(timeout=18) == [7, 8]
                assert edit.result.result(timeout=18).held
            finally:
                gate.resume.set()

        with Session(admission.engine) as check:
            assert check.get_one(PrintJob, job_id).spool_id == 8
            after = _spool_revisions(check)
            assert after[7] == before[7] + 2
            assert after[8] == before.get(8, 0) + 2
            copies = check.exec(
                select(PrintJob).where(col(PrintJob.batch_id).is_not(None))
            ).all()
            assert len(copies) == 2
            assert all(copy.spool_selection_target is None for copy in copies)

    @pytest.mark.parametrize("operation", ["margin", "upload"])
    def test_stock_authority_accepts_existing_actor_fk(
        self, admission: Admission, operation: str
    ):
        gate = Gate(lambda sql, _: sql.startswith("INSERT INTO print_batches"))
        apply = (
            admission.margin
            if operation == "margin"
            else (
                lambda session: admission.send(
                    session, admission.printers[0], start_print=False
                )
            )
        )
        with _race(admission) as (workers, observer):
            batch = _start(workers, admission, admission.batch, gate)
            try:
                assert gate.reached.wait(8), "batch did not acquire the User FK lock"
                authority = _start(workers, admission, apply)
                waited = _blocked(observer, authority, batch, allow_completion=True)
                if waited is not None:
                    assert "FROM users" in waited and "FOR UPDATE" in waited
                    gate.resume.set()
                    authority.result.result(timeout=18)
                    pytest.fail(
                        f"{operation} waited on an unrelated User FK lock: {waited}"
                    )
                result = authority.result.result(timeout=18)
            finally:
                gate.resume.set()
            assert batch.result.result(timeout=18) == [7, 8]

        if operation == "margin":
            assert result == Decimal(5)
        else:
            assert isinstance(result, int)
            with Session(admission.engine) as check:
                assert (
                    check.get_one(PrintJob, result).spool_selection_target
                    == admission.target
                )
                assert check.exec(select(SpoolReservationAttempt)).all() == []

    def test_existing_lease_does_not_wait_behind_admission(
        self, admission: Admission, monkeypatch
    ):
        first_ready = Event()

        async def ready(_provider, *, starting):
            if not first_ready.is_set():
                first_ready.set()
                raise StartRefused(StartRefusal.NOT_READY)

        monkeypatch.setattr(dispatch, "require_ready_to_send", ready)
        printer = admission.printers[0]
        gate = Gate(
            lambda sql, _: sql.startswith("DELETE FROM printer_dispatch_leases")
        )
        with _race(admission) as (workers, observer):
            retiring = _start(
                workers, admission, lambda s: admission.send(s, printer), gate
            )
            try:
                assert gate.reached.wait(8), "old send did not delete the lease"
                contender = _start(
                    workers, admission, lambda s: admission.send(s, printer)
                )
                statement = _blocked(observer, contender, retiring)
                assert statement is not None
                assert "FROM printers" in statement and "FOR NO KEY UPDATE" in statement
                gate.resume.set()
                assert retiring.result.result(timeout=18) == "printer_not_ready"
                winner = contender.result.result(timeout=18)
                assert isinstance(winner, int)
            finally:
                gate.resume.set()

        with Session(admission.engine) as check:
            assert check.get_one(PrinterDispatchLease, printer).job_id == winner
            assert check.exec(select(SpoolReservationAttempt.job_id)).all() == [winner]

    @pytest.mark.parametrize(
        ("contender_index", "resolution"),
        [
            (0, "rejected"),
            (1, "rejected"),
            (1, "cancelled"),
            (1, "did_not_print"),
            (1, "feed"),
            (1, "rebound"),
        ],
        ids=[
            "same-printer",
            "other-printer",
            "cancelled",
            "did-not-print",
            "feed",
            "rebound",
        ],
    )
    def test_failed_lease_settles_before_contending_send(
        self, admission: Admission, contender_index: int, resolution: str
    ):
        printer = admission.printers[0]
        contender_printer = admission.printers[contender_index]
        with Session(admission.engine) as setup:
            existing_id = admission.send(setup, printer)
            assert isinstance(existing_id, int)
            device = setup.get_one(Printer, printer)
            if resolution in {"feed", "rebound"}:
                device.provider = PrinterProvider.BAMBU_LAN
                previous = setup.get_one(PrintJob, existing_id)
                previous.dispatch_attempts = 1
                previous.dispatch_claimed_at = utcnow()
                previous.plate_index = 2
                previous.provider_job_id = "425809"
                attempt = setup.exec(select(SpoolReservationAttempt)).one()
                attempt.plate_index = 2
                if resolution == "rebound":
                    previous.start_requested_at = utcnow()
                    attempt.dispatch_number = previous.dispatch_attempts
                    attempt.state = StockAttemptState.COMMAND_PENDING
                setup.commit()
            version = device.edit_version
            if resolution in {"did_not_print", "rebound"}:
                assert dispatch_leases.fail(
                    setup,
                    dispatch_leases.DispatchAttempt.of(
                        setup.get_one(PrintJob, existing_id)
                    ),
                    dispatch_leases.OUTCOME_UNKNOWN,
                )
                setup.commit()

        def settle(session: Session):
            if resolution == "feed":
                override_session_factory(_WriterFactory(session))
                return printer_jobs._mark_dispatch_failed(
                    dispatch_leases.DispatchAttempt(existing_id, 1),
                    FeedHoldReason.SLOT_EMPTY.value,
                    claim=dispatch_leases.FleetStockClaim(
                        existing_id,
                        printer,
                        1,
                        admission.target,
                        admission.admins[0],
                        version,
                    ),
                )
            if resolution == "rebound":
                filename = session.get_one(PrintJob, existing_id).remote_filename
                session.rollback()
                return PrinterHub(
                    InProcessBus(),
                    session_factory=_WriterFactory(session),
                    provider_builder=ready_printer,
                )._sync_active_job_db(
                    printer,
                    "complete",
                    filename,
                    1.0,
                    {"external_subtask_id": "425809"},
                )
            actor = session.get_one(User, admission.admins[0].user_id)
            if resolution == "cancelled":
                return fleet.resolve_active_job(
                    session, existing_id, "cancelled", actor
                )
            if resolution == "did_not_print":
                return fleet.resolve_dispatch(
                    session,
                    session.get_one(PrintJob, existing_id),
                    DispatchResolution.DID_NOT_PRINT,
                    actor,
                )
            assert dispatch_leases.fail(
                session,
                dispatch_leases.DispatchAttempt(existing_id, 0),
                "provider_command_rejected",
                definitely_not_started=True,
            )
            session.commit()

        gate = Gate(
            lambda sql, _: sql.startswith("DELETE FROM printer_dispatch_leases")
        )
        with _race(admission) as (workers, observer):
            retiring = _start(workers, admission, settle, gate)
            try:
                assert gate.reached.wait(8), "old failure did not delete the lease"

                def admit(s):
                    if resolution in {"feed", "rebound"}:
                        return admission.enqueue(s, 1, contender_printer)
                    return admission.send(s, contender_printer)

                contender = _start(workers, admission, admit)
                statement = _blocked(
                    observer, contender, retiring, allow_completion=True
                )
                gate.resume.set()
                if statement is not None:
                    reverse = _blocked(
                        observer, retiring, contender, allow_completion=True
                    )
                    if reverse is not None:
                        assert statement.startswith("INSERT INTO print_jobs")
                        assert (
                            "FROM system_config" in reverse and "FOR UPDATE" in reverse
                        )
                        _deadlock(retiring, contender, (statement, reverse))
                retiring.result.result(timeout=18)
                winner = contender.result.result(timeout=18)
            finally:
                gate.resume.set()

        with Session(admission.engine) as check:
            retired = check.get_one(PrintJob, existing_id)
            if resolution in {"feed", "rebound"}:
                assert check.get(PrinterDispatchLease, printer) is None
                assert check.get_one(PrintJob, winner).state == PrintJobState.QUEUED
                if resolution == "feed":
                    assert retired.state == PrintJobState.QUEUED
                    assert retired.hold_reason == FeedHoldReason.SLOT_EMPTY
                    assert check.exec(select(SpoolReservationAttempt)).all() == []
                else:
                    assert retired.state == PrintJobState.COMPLETED
                    attempt = check.exec(select(SpoolReservationAttempt)).one()
                    assert attempt.state == StockAttemptState.TERMINAL
                    assert attempt.production_attempt_id is not None
                    assert stock.is_held(check, winner)
                return
            assert (
                retired.error
                == {
                    "rejected": "provider_command_rejected",
                    "cancelled": None,
                    "did_not_print": "operator_confirmed_not_printed",
                }[resolution]
            )
            assert retired.state.value == (
                "cancelled" if resolution == "cancelled" else "failed"
            )
            if contender_printer != printer:
                assert check.get(PrinterDispatchLease, printer) is None
            lease = check.get(PrinterDispatchLease, contender_printer)
            attempts = check.exec(select(SpoolReservationAttempt.job_id)).all()
            if statement is None:
                assert contender_printer == printer
                assert winner == "printer_not_ready"
                assert lease is None
                assert attempts == []
            else:
                assert isinstance(winner, int)
                assert lease is not None and lease.job_id == winner
                assert attempts == [winner]

    def test_postgres_admission_trigger_contract(self, admission: Admission):
        with admission.engine.connect() as session:
            definitions = {
                (table, trigger): (definition, function)
                for table, trigger, definition, function in session.execute(
                    text("""
                        SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid), pg_get_functiondef(t.tgfoid)
                        FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                        WHERE c.relnamespace = current_schema()::regnamespace
                          AND c.relname IN (
                              'print_jobs', 'print_batches', 'print_job_spools',
                              'printer_dispatch_leases', 'spool_reservation_attempts',
                              'print_telemetry_summaries', 'print_failures'
                          )
                          AND NOT t.tgisinternal
                    """)
                )
            }
            constraint = session.execute(
                text("""
                    SELECT pg_get_constraintdef(oid) FROM pg_constraint
                    WHERE conrelid = 'print_jobs'::regclass
                      AND conname = 'fk_print_jobs_requested_by_users'
                """)
            ).scalar_one()
        assert constraint.startswith("FOREIGN KEY (requested_by) REFERENCES users(id)")
        assert set(definitions) == {
            ("print_jobs", "ps_browse_v1"),
            ("print_jobs", "ps_browse_v6"),
            ("print_jobs", "ps_statistics_print_jobs_v2"),
            ("print_telemetry_summaries", "ps_statistics_print_telemetry_summaries_v2"),
            ("print_failures", "ps_analytics_print_failures_v1"),
        }
        insert_delete, advance_revision = definitions["print_jobs", "ps_browse_v1"]
        assert (
            "AFTER INSERT OR DELETE" in insert_delete
            and "FOR EACH STATEMENT" in insert_delete
        )
        assert "INSERT INTO library_revision" in advance_revision
        browse, _ = definitions["print_jobs", "ps_browse_v6"]
        assert (
            "AFTER UPDATE" in browse
            and "FOR EACH ROW" in browse
            and "old.spool_id" in browse
        )
        statistics, capture = definitions["print_jobs", "ps_statistics_print_jobs_v2"]
        assert "FOR EACH ROW" in statistics
        update = capture.split("WHEN 'UPDATE' THEN", 1)[1].split(
            "WHEN 'DELETE' THEN", 1
        )[0]
        assert update.index("'spool', NEW.spool_id") < update.index(
            "'spool', OLD.spool_id"
        )
