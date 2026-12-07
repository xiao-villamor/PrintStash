"""Measure the recent printer, Model and fleet history readers on both databases."""

from datetime import timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from sqlalchemy import delete, event, insert, update
from sqlmodel import Session, create_engine

from app.api.v1.models import get_model_print_jobs
from app.api.v1.printers import list_jobs
from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import PrintJob
from app.modules.printing.fleet import list_queue_page
from tests.containers import fresh_postgres_database, shutdown_containers
from tests.factories import build_file, build_model, build_printer, build_user
from tests.factories.print_history import print_history_rows


def measure(url: str, size: int):
    run_migrations(url)
    engine = create_engine(url)
    with Session(engine) as session:
        admin = build_user(session, superuser=True)
        models = [build_model(session, f"Part {i}") for i in range(10)]
        files = [build_file(session, model) for model in models]
        printers = [build_printer(session, name=f"Printer {i}") for i in range(10)]
        printer_ids = [p.id for p in printers]
        now = utcnow()
        rows = list(
            print_history_rows(
                files, printer_ids, range(size), now - timedelta(minutes=size)
            )
        )

        def write(label, statement, params):
            start = perf_counter()
            session.execute(statement, params)
            session.commit()
            print(
                engine.name,
                size,
                label,
                round((perf_counter() - start) * 1000, 3),
                flush=True,
            )

        table = PrintJob.__table__
        write("insert ms", insert(table), rows)
        session.connection().exec_driver_sql("ANALYZE")
        session.commit()
        if engine.name == "postgresql":
            storage = (
                session.connection()
                .exec_driver_sql("SELECT pg_indexes_size('print_jobs')")
                .scalar_one()
            )
        else:
            storage = (
                session.connection()
                .exec_driver_sql(
                    "SELECT sum(pgsize) FROM dbstat WHERE name IN (SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='print_jobs')"
                )
                .scalar_one()
            )
        print(engine.name, size, "index bytes", storage)
        for label, reader in [
            ("printer", lambda: list_jobs(printer_ids[0], 50, admin, session)),
            ("model", lambda: get_model_print_jobs(models[0].id, admin, session)),
            (
                "fleet",
                lambda: list_queue_page(
                    session,
                    visible_printer_ids=set(printer_ids),
                    history_limit=20,
                    history_offset=10,
                ),
            ),
        ]:
            plans = []

            def capture(conn, cursor, statement, params, context, many, plans=plans):
                if "FROM print_jobs" in statement and "ORDER BY" in statement:
                    prefix = (
                        "EXPLAIN QUERY PLAN "
                        if engine.name == "sqlite"
                        else "EXPLAIN (ANALYZE, BUFFERS) "
                    )
                    raw = conn.connection.cursor()
                    try:
                        raw.execute(prefix + statement, params)
                        plans.append(raw.fetchall())
                    finally:
                        raw.close()

            event.listen(engine, "before_cursor_execute", capture)
            try:
                sample = reader()
            finally:
                event.remove(engine, "before_cursor_execute", capture)
            times = []
            for _ in range(5):
                start = perf_counter()
                reader()
                times.append((perf_counter() - start) * 1000)
            print(
                engine.name,
                size,
                label,
                len(sample),
                "ms",
                round(median(times), 3),
                "plans",
                plans,
                flush=True,
            )
        write("finish update ms", update(table).values(finished_at=now), {})
        write("delete ms", delete(table), {})
    engine.dispose()


if __name__ == "__main__":
    try:
        for size in (200, 10000):
            with TemporaryDirectory() as tmp:
                measure(f"sqlite:///{Path(tmp) / 'history.db'}", size)
            measure(fresh_postgres_database("history_bench"), size)
    finally:
        shutdown_containers()
