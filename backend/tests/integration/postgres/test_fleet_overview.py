"""Workshop attention skips ordinary failures on PostgreSQL."""

from datetime import timedelta

from sqlalchemy import insert
from sqlmodel import Session, create_engine

from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import PrinterRole, PrintJob, PrintJobState
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.db.url import normalize_database_url
from app.modules.printing.fleet_overview import _attention_candidates, read_overview
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_user,
    grant_printer_role,
)
from tests.factories.print_history import print_history_rows


class TestUnknownDispatchLane:
    def test_selects_unresolved_dispatches_through_partial_index(self):
        url = fresh_postgres_database("workshop_attention")
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        try:
            with Session(engine) as session:
                operator = build_user(session)
                files = [build_file(session, build_model(session)) for _ in range(10)]
                printers = [build_printer(session) for _ in range(10)]
                printer_ids = [printer.id for printer in printers]
                grant_printer_role(session, operator, printers[0], PrinterRole.CONTROL)
                grant_printer_role(session, operator, printers[1], PrinterRole.VIEW)
                unknown = [
                    build_print_job(
                        session,
                        files[0],
                        printer=printer,
                        state=PrintJobState.FAILED,
                        error=DISPATCH_OUTCOME_UNKNOWN,
                    )
                    for printer in printers[:2]
                ]
                epoch = utcnow() - timedelta(days=10)
                candidates = _attention_candidates().compile(
                    engine, compile_kwargs={"literal_binds": True}
                )
                previous = 0
                for size in (2_000, 20_000):
                    session.execute(
                        insert(PrintJob),
                        list(
                            print_history_rows(
                                files, printer_ids, range(previous, size), epoch
                            )
                        ),
                    )
                    session.commit()
                    for with_statistics in (False, True):
                        connection = session.connection()
                        if with_statistics:
                            connection.exec_driver_sql("ANALYZE print_jobs")
                        plan = (
                            connection.exec_driver_sql(
                                f"EXPLAIN (ANALYZE, BUFFERS) {candidates}"
                            )
                            .scalars()
                            .all()
                        )
                        assert any(
                            "ix_print_jobs_live_unknown_dispatch" in operation
                            for operation in plan
                        ), plan
                        assert [
                            row.job.id
                            for row in read_overview(session, operator, {}).attention
                        ] == [unknown[0].id]
                    previous = size
        finally:
            engine.dispose()
