"""Measure Document reads, capture history and indexed writes on disposable databases.

From backend: PYTHONPATH=. uv run python benchmarks/database/library_queries.py
"""

from datetime import timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from sqlalchemy import delete, event, insert, update
from sqlmodel import Session, create_engine

from app.api.v1.documents import list_document_trash, list_documents
from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import (
    Document,
    DocumentKind,
    MultipartModel,
    ProvenanceCapture,
    User,
)
from app.modules.printing.printer_files import sync_printer_files
from tests._statements import StatementLog
from tests.containers import fresh_postgres_database, shutdown_containers
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_provenance_source,
    build_user,
    grant_collection_role,
)
from tests.factories.library_scale import build_library_at_scale


def measure(url: str, size: int) -> None:
    engine = create_engine(url)
    run_migrations(url)
    table = Document.__table__
    with Session(engine) as session:
        root = build_collection(session, "Shared")
        user = build_user(session)
        grant_collection_role(session, user, root)
        user_id = user.id
        tree = build_library_at_scale(
            session, collections=max(8, size // 20), models=0, under=root
        )
        now = utcnow()
        rows = [
            dict(
                name=f"Guide {i}",
                kind=DocumentKind.MARKDOWN,
                body="x" * 2048,
                collection_id=tree.collection_ids[
                    0 if i % 5 else i % len(tree.collection_ids)
                ],
                deleted_at=now if i % 50 == 0 else None,
                updated_at=now - timedelta(seconds=i),
            )
            for i in range(size)
        ]
        for label, statement, params in [
            ("insert", insert(table), rows),
            (
                "update",
                update(table).where(table.c.name == "Guide 1").values(body="edited"),
                {},
            ),
            ("delete", delete(table).where(table.c.name == "Guide 2"), {}),
        ]:
            start = perf_counter()
            session.execute(statement, params)
            session.commit()
            print(
                engine.name,
                size,
                label,
                round((perf_counter() - start) * 1000, 2),
                "ms",
                flush=True,
            )
        session.connection().exec_driver_sql("ANALYZE")
        session.commit()

    for trash in (False, True):
        samples = []
        calls = []
        for iteration in range(4):
            with Session(engine) as session:
                actor = session.get(User, user_id)
                assert actor is not None

                def record(
                    conn,
                    cursor,
                    statement,
                    parameters,
                    context,
                    executemany,
                    calls=calls,
                ):
                    calls.append((statement, parameters))

                calls.clear()
                event.listen(engine, "before_cursor_execute", record)
                start = perf_counter()
                try:
                    items = (
                        list_document_trash(actor, session)
                        if trash
                        else list_documents(
                            None, None, False, None, 100, 0, actor, session
                        )
                    )
                finally:
                    event.remove(engine, "before_cursor_execute", record)
                samples.append((perf_counter() - start) * 1000)
                if iteration == 0:
                    prefix = (
                        "EXPLAIN QUERY PLAN "
                        if engine.name == "sqlite"
                        else "EXPLAIN (ANALYZE, BUFFERS) "
                    )
                    for sql, params in dict((s, p) for s, p in calls).items():
                        print(
                            session.connection()
                            .exec_driver_sql(prefix + sql, params)
                            .all()
                        )
        print(
            engine.name,
            size,
            "trash" if trash else "live",
            len(items),
            len(calls),
            round(median(samples[1:]), 2),
            "ms",
            flush=True,
        )
    # Compare one of the removed secondary indexes under indexed-key churn.
    # Measure committed batches, including the indexes present on this revision.
    multipart = MultipartModel.__table__
    with engine.begin() as conn:
        started = perf_counter()
        conn.execute(
            insert(multipart),
            [dict(slug=f"kit-{i}", name=f"Kit {i}") for i in range(size)],
        )
    print(
        engine.name, size, "kit insert ms", round((perf_counter() - started) * 1000, 2)
    )
    with engine.begin() as conn:
        if engine.name == "postgresql":
            storage = conn.exec_driver_sql(
                "SELECT pg_indexes_size('multipart_models')"
            ).scalar_one()
        else:
            storage = (
                conn.exec_driver_sql("PRAGMA page_count").scalar_one()
                - conn.exec_driver_sql("PRAGMA freelist_count").scalar_one()
            ) * conn.exec_driver_sql("PRAGMA page_size").scalar_one()
        print(
            engine.name,
            size,
            "index bytes (Postgres) or occupied database bytes (SQLite)",
            storage,
        )
    for label, change in (
        ("update", update(multipart).values(slug=multipart.c.slug + "-v2")),
        ("delete", delete(multipart)),
    ):
        started = perf_counter()
        with engine.begin() as conn:
            conn.execute(change)
        print(
            engine.name,
            size,
            "kit",
            label,
            "ms",
            round((perf_counter() - started) * 1000, 2),
        )
    with Session(engine) as session:
        model = build_model(session)
        source = build_provenance_source(session, model)
        source_id = source.id
    captures = ProvenanceCapture.__table__
    history = [
        dict(
            provenance_source_id=source_id,
            captured_at=now - timedelta(seconds=i),
            snapshot_sha256=f"{i:064x}",
            snapshot_json="{}",
            adapter_version="bench",
        )
        for i in range(size)
    ]
    started = perf_counter()
    with engine.begin() as conn:
        conn.execute(insert(captures), history)
    print(
        engine.name,
        size,
        "capture insert ms",
        round((perf_counter() - started) * 1000, 2),
    )
    with engine.begin() as conn:
        conn.exec_driver_sql("ANALYZE")
        newest = (
            captures.select()
            .where(captures.c.provenance_source_id == source_id)
            .order_by(captures.c.captured_at.desc())
            .limit(1)
        )
        prefix = (
            "EXPLAIN QUERY PLAN "
            if engine.name == "sqlite"
            else "EXPLAIN (ANALYZE, BUFFERS) "
        )
        compiled = newest.compile(engine, compile_kwargs={"literal_binds": True})
        print("capture plan", conn.exec_driver_sql(prefix + str(compiled)).all())
        if engine.name == "postgresql":
            print(
                "capture index bytes",
                conn.exec_driver_sql(
                    "SELECT pg_indexes_size('provenance_captures')"
                ).scalar_one(),
            )
        else:
            print(
                "capture occupied database bytes",
                (
                    conn.exec_driver_sql("PRAGMA page_count").scalar_one()
                    - conn.exec_driver_sql("PRAGMA freelist_count").scalar_one()
                )
                * conn.exec_driver_sql("PRAGMA page_size").scalar_one(),
            )
        samples = []
        for _ in range(21):
            started = perf_counter()
            assert (
                conn.execute(newest).one().snapshot_sha256
                == history[0]["snapshot_sha256"]
            )
            samples.append((perf_counter() - started) * 1000)
        print(engine.name, size, "capture latest ms", round(median(samples[1:]), 3))
    with Session(engine) as session:
        printer = build_printer(session)
        printer_id = printer.id
        assert printer_id is not None
        model = build_model(session)
        gcode = build_file(
            session,
            model,
            filename="fixture.gcode",
            file_type="gcode",
            size_bytes=12345,
        )
        build_print_job(
            session,
            gcode,
            printer=printer,
            remote_filename="sent.gcode",
            source="vault",
        )
        reported = [
            {"path": f"machine-{i}.gcode", "size": 12345 if i % 8 == 0 else i}
            for i in range(size // 10)
        ] + [{"path": "sub/fixture.gcode"}, {"path": "sent.gcode"}]
        log = StatementLog()
        plans = {}

        def explain_inventory(conn, cursor, statement, params, context, many):
            # Capture only the matching ladder. EXPLAIN ANALYZE executes SELECT.
            if "row_number()" not in statement:
                return
            raw = conn.connection.cursor()
            try:
                prefix = (
                    "EXPLAIN QUERY PLAN "
                    if engine.name == "sqlite"
                    else "EXPLAIN (ANALYZE, BUFFERS) "
                )
                raw.execute(prefix + statement, params)
                plans[statement] = raw.fetchall()
            finally:
                raw.close()

        for kind in ("first sync", "repeat sync", "removed half"):
            if kind == "removed half":
                reported = reported[::2]
            started = perf_counter()
            with log.recording():
                result = sync_printer_files(
                    session, printer_id=printer_id, remote_files=reported
                )
            elapsed = (perf_counter() - started) * 1000
            print(
                engine.name,
                len(reported),
                kind,
                len(result),
                log.count,
                round(elapsed, 2),
                "ms",
                flush=True,
            )
        # Keep plan collection outside the timed runs.
        event.listen(engine, "before_cursor_execute", explain_inventory)
        try:
            sync_printer_files(
                session, printer_id=printer_id, remote_files=reported[:16]
            )
        finally:
            event.remove(engine, "before_cursor_execute", explain_inventory)
        for plan in plans.values():
            print(engine.name, "inventory matching plan", plan)
    engine.dispose()


if __name__ == "__main__":
    try:
        for size in (100, 10000):
            with TemporaryDirectory() as tmp:
                measure(f"sqlite:///{Path(tmp) / 'library.db'}", size)
        for size in (100, 10000):
            measure(fresh_postgres_database("document_bench"), size)
    finally:
        shutdown_containers()
