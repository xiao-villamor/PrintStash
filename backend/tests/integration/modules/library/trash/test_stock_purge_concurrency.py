"""Independent database sessions exercise purge against reservation writers."""

from concurrent.futures import Future, ThreadPoolExecutor
from queue import Empty, Queue
from threading import Event
from time import monotonic

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, create_engine, select

from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import (
    DispatchResolution,
    File,
    LibraryRevision,
    Model,
    Printer,
    PrintJob,
    PrintJobState,
    SpoolReservationAttempt,
    StockAttemptState,
    StorageDeleteIntent,
)
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    override_session_factory,
)
from app.db.transactions import begin_write, read_snapshot
from app.db.url import normalize_database_url
from app.modules.library import revisions, trash
from app.modules.library.model_views import browse
from app.modules.printing import (
    dispatch_leases,
    production_attempts,
    spool_reservations,
)
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_model,
    build_print_job,
    build_printer,
    build_stored_file,
    build_user,
    print_job_config,
)


@pytest.fixture
def purge_engine(request, tmp_path):
    url = (
        fresh_postgres_database("stock_purge")
        if request.param == "postgres"
        else f"sqlite:///{tmp_path / 'purge.sqlite'}"
    )
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _set_sqlite_pragmas)
    try:
        yield engine
    finally:
        engine.dispose()


def _artifact(session, storage):
    return build_stored_file(
        session, storage, build_model(session), filename="plate.gcode"
    )


def _claim(session, artifact, *, ambiguous=False):
    now = utcnow()
    job = build_print_job(
        session,
        artifact,
        state=PrintJobState.FAILED if ambiguous else PrintJobState.UPLOADING,
        error=DISPATCH_OUTCOME_UNKNOWN if ambiguous else None,
        spool_selection_target="stock-target",
        dispatch_claimed_at=now,
        start_requested_at=now if ambiguous else None,
    )
    session.add(
        SpoolReservationAttempt(
            job_id=job.id,
            printer_id=None,
            plate_index=None,
            selection_target="stock-target",
            state=(
                StockAttemptState.COMMAND_PENDING
                if ambiguous
                else StockAttemptState.CLAIMED
            ),
            demands_g={"12": "60"},
        )
    )
    session.commit()
    return job.id


def _signal_sqlite_write(engine, signal, *, statement_prefix):
    @event.listens_for(engine, "before_cursor_execute")
    def before_cursor_execute(_conn, _cursor, statement, _params, _context, _many):
        if statement.startswith(statement_prefix):
            signal.set()


def _stage_admission(session, file_id, printer_id):
    artifact = session.get_one(File, file_id)
    now = utcnow()
    job = print_job_config(
        artifact,
        printer_id=printer_id,
        state=PrintJobState.UPLOADING,
        spool_selection_target="stock-target",
        dispatch_claimed_at=now,
    )
    session.add(job)
    session.flush()
    session.add(
        SpoolReservationAttempt(
            job_id=job.id,
            printer_id=printer_id,
            plate_index=None,
            selection_target="stock-target",
            state=StockAttemptState.CLAIMED,
            demands_g={"12": "60"},
        )
    )
    session.flush()
    return job


def _publish_pg_writer(session: Session, pids: Queue[int]) -> None:
    session.execute(text("SET LOCAL statement_timeout = '22s'"))
    session.execute(text("SET LOCAL deadlock_timeout = '5s'"))
    pids.put(_pg_pid(session))


def _pg_pid(session: Session) -> int:
    return session.execute(text("SELECT pg_backend_pid()")).scalar_one()


def _writer_pid(pids: Queue[int]) -> int:
    try:
        return pids.get(timeout=10)
    except Empty:
        pytest.fail("database writer did not publish its PID")


def _wait_for_pg_block(
    observer, *, waiter: int, blocker: int, pending: Future, stop: Event | None = None
) -> str | None:
    deadline = monotonic() + 8
    interval = Event()
    last = None
    while monotonic() < deadline:
        if stop is not None and stop.is_set():
            return None
        if pending.done():
            pytest.fail(
                f"PID {waiter} finished before it blocked: {pending.exception()!r}"
            )
        last = observer.execute(
            text(
                "SELECT pg_blocking_pids(pid), query FROM pg_stat_activity WHERE pid = :pid"
            ),
            {"pid": waiter},
        ).one()
        blockers, statement = last
        if blocker in blockers:
            return statement
        interval.wait(0.01)
    pytest.fail(
        f"PID {waiter} did not wait for PID {blocker}; last observation: {last!r}"
    )


def _wait_for_job_writer(engine, pending, holder, waiting_pid, sqlite_statement):
    if engine.dialect.name == "sqlite":
        assert sqlite_statement.wait(timeout=10)
        assert not pending.done()
        return
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        waiter = _writer_pid(waiting_pid)
        query = _wait_for_pg_block(
            observer,
            waiter=waiter,
            blocker=_pg_pid(holder),
            pending=pending,
        )
        assert query is not None and query.startswith("SELECT print_jobs.")
        # PostgreSQL may truncate the ORM's full-row SELECT before its
        # FOR UPDATE clause. A locking SELECT holds RowShareLock on the table.
        assert observer.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks "
                "WHERE pid = :pid AND relation = 'print_jobs'::regclass "
                "AND mode = 'RowShareLock' AND granted)"
            ),
            {"pid": waiter},
        ).scalar_one()


class TestStockPurgeConcurrency:
    @pytest.mark.parametrize("purge_engine", ["sqlite"], indirect=True)
    def test_preflighted_file_purge_retains_caller_owned_storage(
        self, purge_engine, storage
    ):
        with Session(purge_engine) as session:
            file = _artifact(session, storage)
            file_id, path = file.id, file.path
            trash.hard_delete_file(
                session, file, ownership_preflighted=True, prepared_deletions=[]
            )
            session.commit()

        with Session(purge_engine) as check:
            assert check.get(File, file_id) is None
            assert check.exec(select(StorageDeleteIntent)).all() == []
            assert storage.exists(path)

    @pytest.mark.parametrize(
        "purge_engine",
        ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)],
        indirect=True,
    )
    def test_purge_observes_committed_release(self, purge_engine, storage):
        purge_entered = Event()
        purge_pid: Queue[int] = Queue()
        postgres = purge_engine.dialect.name == "postgresql"

        def purge(file_id):
            with Session(purge_engine) as session:
                if postgres:
                    _publish_pg_writer(session, purge_pid)
                artifact = session.get_one(File, file_id)
                trash.hard_delete_file(session, artifact)
                session.commit()

        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            Session(purge_engine) as release,
        ):
            artifact = _artifact(release, storage)
            file_id = artifact.id
            job_id = _claim(release, artifact, ambiguous=True)
            begin_write(release, immediate=True)
            job = production_attempts.lock_job(release, job_id)
            assert job is not None
            assert dispatch_leases.settle_unknown(
                release, job, DispatchResolution.DID_NOT_PRINT
            )
            if not postgres:
                _signal_sqlite_write(
                    purge_engine,
                    purge_entered,
                    statement_prefix="UPDATE files SET purge_token",
                )
            purged = pool.submit(purge, file_id)
            try:
                _wait_for_job_writer(
                    purge_engine, purged, release, purge_pid, purge_entered
                )
            finally:
                release.commit()
            purged.result(timeout=10)

        with Session(purge_engine) as check:
            assert check.get(File, file_id) is None

    @pytest.mark.parametrize(
        "purge_engine",
        ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)],
        indirect=True,
    )
    def test_release_survives_purge_conflict(self, purge_engine, storage):
        release_entered = Event()
        release_pid: Queue[int] = Queue()
        postgres = purge_engine.dialect.name == "postgresql"

        def release(job_id):
            with Session(purge_engine) as session:
                if postgres:
                    _publish_pg_writer(session, release_pid)
                begin_write(session, immediate=True)
                job = production_attempts.lock_job(session, job_id)
                assert job is not None
                spool_reservations.stage_no_start(session, job)
                session.commit()

        with ThreadPoolExecutor(max_workers=1) as pool, Session(purge_engine) as purge:
            artifact = _artifact(purge, storage)
            file_id = artifact.id
            job_id = _claim(purge, artifact)
            with pytest.raises(
                trash.PurgeConflictError, match="stock_accounting_pending"
            ):
                trash.hard_delete_file(purge, artifact)
            if not postgres:
                _signal_sqlite_write(
                    purge_engine, release_entered, statement_prefix="BEGIN IMMEDIATE"
                )
            released = pool.submit(release, job_id)
            try:
                _wait_for_job_writer(
                    purge_engine, released, purge, release_pid, release_entered
                )
            finally:
                purge.rollback()
            released.result(timeout=10)

        with Session(purge_engine) as check:
            assert check.get(File, file_id) is not None
            assert check.get(PrintJob, job_id) is not None
            assert (
                check.exec(
                    select(SpoolReservationAttempt).where(
                        SpoolReservationAttempt.job_id == job_id
                    )
                ).first()
                is None
            )

    @pytest.mark.postgres
    @pytest.mark.parametrize("purge_engine", ["postgres"], indirect=True)
    @pytest.mark.parametrize(
        "resource", ["file", "model", "expired_models", "printer", "scheduled_printers"]
    )
    def test_late_admission_cannot_lose_its_owner(
        self, purge_engine, storage, monkeypatch, resource
    ):
        inspected = Event()
        resume_purge = Event()
        commit_admission = Event()
        admission_staged = Event()
        purge_pid: Queue[int] = Queue()
        admission_pid: Queue[int] = Queue()
        stock_scope = trash._stock_safe_job_scope
        is_printer = resource in {"printer", "scheduled_printers"}
        scans = 0

        def pause_after_inspection(session, *args, **kwargs):
            nonlocal scans
            scope = stock_scope(session, *args, **kwargs)
            scans += 1
            if resource == "scheduled_printers":
                if scans == 1:
                    return scope
                _publish_pg_writer(session, purge_pid)
            inspected.set()
            assert resume_purge.wait(timeout=15), "purge barrier expired"
            return scope

        monkeypatch.setattr(trash, "_stock_safe_job_scope", pause_after_inspection)
        with Session(purge_engine) as setup:
            if resource == "expired_models":
                sibling_model = build_model(setup, deleted_at=utcnow())
                sibling = build_stored_file(
                    setup, storage, sibling_model, filename="sibling.gcode"
                )
                sibling_id, sibling_path = sibling.id, sibling.path
                model = build_model(setup, deleted_at=utcnow())
                artifact = build_stored_file(
                    setup, storage, model, filename="plate.gcode"
                )
            else:
                artifact = _artifact(setup, storage)
            file_id, model_id, path = artifact.id, artifact.model_id, artifact.path
            if resource == "scheduled_printers":
                sibling_printer_id = build_printer(setup, deleted_at=utcnow()).id
            printer_id = (
                build_printer(setup, deleted_at=utcnow()).id if is_printer else None
            )

        def purge():
            if resource == "scheduled_printers":
                override_session_factory(SQLiteSessionFactory(purge_engine))
                return trash.gc_soft_deleted(retention_days=0)
            with Session(purge_engine) as session:
                _publish_pg_writer(session, purge_pid)
                if resource == "file":
                    trash.hard_delete_file(session, session.get_one(File, file_id))
                elif resource == "model":
                    trash.hard_delete_model(session, session.get_one(Model, model_id))
                elif resource == "expired_models":
                    trash.hard_delete_expired_models(session, 0)
                else:
                    trash.hard_delete_printer(
                        session, session.get_one(Printer, printer_id)
                    )
                session.commit()

        def admit():
            with Session(purge_engine) as session:
                _publish_pg_writer(session, admission_pid)
                job = _stage_admission(session, file_id, printer_id)
                revision = session.get_one(LibraryRevision, 1).revision
                admission_staged.set()
                assert commit_admission.wait(timeout=15), "admission barrier expired"
                job_id = job.id
                session.commit()
                return job_id, revision

        with (
            ThreadPoolExecutor(max_workers=2) as pool,
            purge_engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as observer,
        ):
            purged = pool.submit(purge)
            admitted = None
            try:
                assert inspected.wait(timeout=10), "purge did not inspect jobs"
                purger = _writer_pid(purge_pid)
                with Session(purge_engine) as reader:
                    initial_browse = browse.revision(reader)
                admitted = pool.submit(admit)
                writer = _writer_pid(admission_pid)
                blocked_query = _wait_for_pg_block(
                    observer,
                    waiter=writer,
                    blocker=purger,
                    pending=admitted,
                    stop=admission_staged,
                )
                resume_purge.set()
                if blocked_query is not None:
                    # On the broken order admission waits inside INSERT, even
                    # though its owner FK already holds KEY SHARE.
                    assert "INSERT INTO print_jobs" in blocked_query
                owner_query = _wait_for_pg_block(
                    observer, waiter=purger, blocker=writer, pending=purged
                )
                if blocked_query is not None:
                    # Let both transactions finish so the regression reports
                    # the server's actual deadlock victim, irrespective of PID.
                    commit_admission.set()
                    errors = [
                        future.exception(timeout=12) for future in (purged, admitted)
                    ]
                    assert any(
                        getattr(getattr(error, "orig", None), "sqlstate", None)
                        == "40P01"
                        for error in errors
                    ), errors
                    pytest.fail(
                        "admission and purge formed a PostgreSQL deadlock (40P01)"
                    )
                assert owner_query is not None
                assert f"FROM {'printers' if is_printer else 'files'}" in owner_query
                assert "FOR UPDATE" in owner_query
                assert (
                    observer.execute(
                        text(
                            "SELECT count(*) FROM pg_locks "
                            "WHERE locktype = 'advisory' AND pid IN (:purger, :writer)"
                        ),
                        {"purger": purger, "writer": writer},
                    ).scalar_one()
                    == 0
                )
                with Session(purge_engine) as snapshot, read_snapshot(snapshot):
                    assert browse.revision(snapshot) == initial_browse
                    commit_admission.set()
                    job_id, revision = admitted.result(timeout=10)
                    if resource == "scheduled_printers":
                        result = purged.result(timeout=10)
                        assert result["rows"] == result["resources_blocked"] == 1
                    else:
                        with pytest.raises(
                            trash.StockPurgeConflictError,
                            match="stock_accounting_pending",
                        ):
                            purged.result(timeout=10)
                    assert browse.revision(snapshot) == initial_browse
                    assert snapshot.get(PrintJob, job_id) is None
            finally:
                resume_purge.set()
                commit_admission.set()

        with Session(purge_engine) as check:
            if resource == "scheduled_printers":
                assert check.get(Printer, sibling_printer_id) is None
            else:
                assert check.get_one(LibraryRevision, 1).revision == revision
            assert check.get_one(Model, model_id).purge_token is None
            assert check.get_one(File, file_id).purge_token is None
            job = check.get_one(PrintJob, job_id)
            assert job.file_id == file_id
            assert job.model_id == model_id
            assert job.printer_id == printer_id
            if printer_id is not None:
                assert check.get_one(Printer, printer_id).deleted_at is not None
            if resource == "expired_models":
                assert check.get_one(File, sibling_id).purge_token is None
                assert storage.exists(sibling_path)
            attempt = check.exec(
                select(SpoolReservationAttempt).where(
                    SpoolReservationAttempt.job_id == job_id
                )
            ).one()
            assert attempt.state is StockAttemptState.CLAIMED
            assert attempt.printer_id == printer_id
            assert (
                attempt.selection_target == job.spool_selection_target == "stock-target"
            )
            assert check.exec(select(StorageDeleteIntent)).all() == []
            assert storage.exists(path)

    @pytest.mark.postgres
    @pytest.mark.parametrize("purge_engine", ["postgres"], indirect=True)
    def test_model_purge_yields_to_revision_owner(self, purge_engine, storage):
        with Session(purge_engine) as edit, Session(purge_engine) as purge:
            file = _artifact(edit, storage)
            file_id, model_id, path = file.id, file.model_id, file.path
            actor = build_user(edit, superuser=True)
            edit.execute(text("SET LOCAL statement_timeout = '8s'"))
            revisions.SQLRevisionUnitOfWork(edit, actor).load(model_id)
            purge.execute(text("SET LOCAL statement_timeout = '8s'"))
            with pytest.raises(
                trash.PurgeConflictError, match="storage_cleanup_blocked"
            ):
                trash.hard_delete_model(purge, purge.get_one(Model, model_id))
            purge.rollback()
            # A revision edit owns Model before it changes the File. It can
            # finish without waiting on any surviving lock from the purge.
            file = edit.exec(
                select(File).where(File.id == file_id).with_for_update()
            ).one()
            file.revision_label = "edited"
            edit.commit()

        with Session(purge_engine) as check:
            assert check.get_one(Model, model_id).purge_token is None
            assert check.get_one(File, file_id).revision_label == "edited"
            assert check.exec(select(StorageDeleteIntent)).all() == []
            assert storage.exists(path)

    @pytest.mark.postgres
    @pytest.mark.parametrize("purge_engine", ["postgres"], indirect=True)
    def test_committed_purge_refuses_admission(self, purge_engine, storage):
        admission_pid: Queue[int] = Queue()
        with Session(purge_engine) as purge:
            file = _artifact(purge, storage)
            file_id, model_id, path = file.id, file.model_id, file.path
            previous_revision = browse.revision(purge)
            # The standard PostgreSQL reset truncates the singleton as well.
            purge.execute(
                text("TRUNCATE TABLE library_revision RESTART IDENTITY CASCADE")
            )
            purge.commit()
            assert purge.get(LibraryRevision, 1) is None
            purger = purge.execute(text("SELECT pg_backend_pid()")).scalar_one()
            trash.hard_delete_file(purge, file)
            purge.flush()

            def admit():
                with Session(purge_engine) as session:
                    _publish_pg_writer(session, admission_pid)
                    # Use identities read while the purger's deletion was
                    # still uncommitted, as a stale admission request can.
                    _stage_admission(session, file_id, None)
                    session.commit()

            with (
                ThreadPoolExecutor(max_workers=1) as pool,
                purge_engine.connect().execution_options(
                    isolation_level="AUTOCOMMIT"
                ) as observer,
            ):
                admitted = pool.submit(admit)
                try:
                    query = _wait_for_pg_block(
                        observer,
                        waiter=_writer_pid(admission_pid),
                        blocker=purger,
                        pending=admitted,
                    )
                    assert query is not None
                    assert "INSERT INTO print_jobs" in query
                    purge.commit()
                    with pytest.raises(IntegrityError) as stopped:
                        admitted.result(timeout=10)
                    assert stopped.value.orig.sqlstate == "23503"
                    assert (
                        stopped.value.orig.diag.constraint_name
                        == "fk_print_jobs_file_id_files"
                    )
                finally:
                    purge.rollback()

        with Session(purge_engine) as check:
            assert browse.revision(check) != previous_revision
            assert check.get(Model, model_id) is not None
            assert check.get(File, file_id) is None
            assert check.exec(select(PrintJob)).all() == []
            assert check.exec(select(SpoolReservationAttempt)).all() == []
            intent = check.exec(
                select(StorageDeleteIntent).where(
                    StorageDeleteIntent.resource_kind == "file",
                    StorageDeleteIntent.resource_id == str(file_id),
                    StorageDeleteIntent.key == path,
                )
            ).one()
            assert intent.sha256
            assert storage.exists(path)
