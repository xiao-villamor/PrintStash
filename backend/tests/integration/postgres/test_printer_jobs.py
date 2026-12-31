"""The scheduler can publish routing changes while a different job leaves a lane."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
from time import monotonic

from sqlalchemy import event, text
from sqlmodel import Session, create_engine

from app.db.migrate import run_migrations
from app.db.models import PrinterDispatchLease, PrintJob, PrintJobState, User
from app.db.session import SQLiteSessionFactory, override_session_factory
from app.db.url import normalize_database_url
from app.modules.printing import dispatch_leases, fleet, printer_jobs
from tests.containers import fresh_postgres_database
from tests.factories import a_gcode_artifact, build_print_job, build_printer, build_user


class TestConcurrentScheduling:
    def test_tail_deletion_allows_a_claim_after_routing_changes(self):
        url = fresh_postgres_database("scheduler_lane")
        run_migrations(url)
        engine = create_engine(
            normalize_database_url(url),
            connect_args={"options": "-c lock_timeout=15000"},
        )
        try:
            with Session(engine) as setup:
                operator = build_user(setup, superuser=True)
                ready = build_printer(setup, "Ready")
                draining = build_printer(setup, "Draining", drain_mode=True)
                file = a_gcode_artifact(setup, "Shared queue")

                def queued(printer, position):
                    row = build_print_job(
                        setup,
                        file,
                        printer=printer,
                        queue_position=position,
                        routing_strategy="manual",
                        requested_by=operator.id,
                    )
                    return int(row.id)

                # The ready job has the lower ID, but the routing change for
                # the earlier job is encountered first by the scheduler.
                candidate = queued(ready, 2)
                stalled = queued(draining, 1)
                tail = queued(ready, 3)
                actor_id, printer_id = int(operator.id), int(ready.id)

            routed: Queue[int] = Queue()
            deleting: Queue[int] = Queue()
            resume = Event()

            @event.listens_for(engine, "after_cursor_execute")
            def after_route(connection, _cursor, statement, *_args):
                if (
                    not resume.is_set()
                    and statement.startswith("UPDATE print_jobs SET")
                    and "blocked_reason=" in statement
                ):
                    pid = connection.execute(
                        text("SELECT pg_backend_pid()")
                    ).scalar_one()
                    routed.put(pid)
                    assert resume.wait(12)

            def claim():
                override_session_factory(SQLiteSessionFactory(engine))
                return printer_jobs._claim_next_sync()

            def remove_tail():
                with Session(engine) as writer:
                    actor = writer.get_one(User, actor_id)
                    deleting.put(
                        writer.execute(text("SELECT pg_backend_pid()")).scalar_one()
                    )
                    return fleet.delete_queue_job(writer, tail, actor).id

            with ThreadPoolExecutor(max_workers=2) as pool, Session(engine) as observer:
                claimed = pool.submit(claim)
                try:
                    scheduler_pid = routed.get(timeout=10)
                    removed = pool.submit(remove_tail)
                    deleting_pid = deleting.get(timeout=5)
                    deadline = monotonic() + 5
                    while True:
                        blockers = observer.execute(
                            text("SELECT pg_blocking_pids(:pid)"), {"pid": deleting_pid}
                        ).scalar_one()
                        if scheduler_pid in blockers:
                            break
                        assert not removed.done() and monotonic() < deadline
                        resume.wait(0.01)
                finally:
                    resume.set()
                assert claimed.result(timeout=12) == dispatch_leases.DispatchAttempt(
                    candidate, 1
                )
                assert removed.result(timeout=12) == tail

            with Session(engine) as check:
                assert (
                    check.get_one(PrintJob, stalled).blocked_reason
                    == "printer_unavailable"
                )
                assert (
                    check.get_one(PrintJob, candidate).state is PrintJobState.UPLOADING
                )
                assert (
                    check.get_one(PrinterDispatchLease, printer_id).job_id == candidate
                )
                assert check.get_one(PrintJob, tail).deleted_at is not None
        finally:
            engine.dispose()
