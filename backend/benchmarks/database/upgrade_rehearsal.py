"""Rehearse release restart and populated index builds in newly allocated databases."""

import argparse
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter

from sqlalchemy import insert
from sqlmodel import Session, create_engine

from alembic import command
from app.core.time import utcnow
from app.db.migrate import _alembic_config, run_migrations, schema_is_current
from app.db.models import PrintJob, ProvenanceCapture
from app.db.stored_ids import stored_id
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database, shutdown_containers
from tests.factories import (
    build_file,
    build_model,
    build_printer,
    build_provenance_source,
)
from tests.factories.migration_rows import (
    RELEASED_V0121_REVISION,
    create_released_v0121_postgres_schema,
    create_released_v0121_sqlite_schema,
    orm_writable,
    seed_released_job_history,
)
from tests.factories.print_history import print_history_rows


def restart(url, root, engine):
    with engine.begin() as conn:
        create_schema = (
            create_released_v0121_sqlite_schema
            if engine.name == "sqlite"
            else create_released_v0121_postgres_schema
        )
        create_schema(conn)
        seed_released_job_history(conn)
    command.stamp(_alembic_config(url), RELEASED_V0121_REVISION)
    env = dict(
        os.environ,
        VAULT_DATA_ROOT=str(root),
        VAULT_DB_URL=url,
        VAULT_PROCESS_ROLE="api",
        HF_HUB_OFFLINE="1",
    )
    code = """
from fastapi.testclient import TestClient
from app.db.migrate import run_migrations
run_migrations()
from app.main import app
with TestClient(app) as client:
    response = client.get('/api/v1/health')
    assert response.status_code == 200, response.text
"""
    for attempt in (1, 2):
        subprocess.run([sys.executable, "-c", code], env=env, check=True, timeout=120)
        with engine.connect() as conn:
            assert conn.exec_driver_sql(
                "SELECT id, kind, state, owner_user_id FROM jobs WHERE id IN ('legacy-completed','legacy-running','legacy-url') ORDER BY id"
            ).all() == [
                ("legacy-completed", "ingestion.upload", "completed", 1),
                ("legacy-running", "ingestion.upload", "failed", 1),
                ("legacy-url", "ingestion.url", "completed", 1),
            ]
            assert conn.exec_driver_sql(
                "SELECT job_id, owner_user_id FROM inbox_items WHERE id=1"
            ).one() == ("legacy-completed", 1)
        print(
            engine.name,
            "release startup",
            attempt,
            "healthy; references preserved",
            flush=True,
        )


@contextmanager
def disk_samples(database):
    """Sample SQLite main, journal and WAL bytes; include both endpoints."""
    stop = Event()

    def size():
        return sum(
            p.stat().st_size
            for p in database.parent.glob(database.name + "*")
            if p.suffix != ".shm" and not p.name.endswith("-shm") and p.is_file()
        )

    samples = [size()]

    def sample():
        while not stop.wait(0.005):
            try:
                samples.append(size())
            except FileNotFoundError:
                continue  # SQLite removed a journal between enumeration and stat.

    thread = Thread(target=sample)
    thread.start()
    try:
        yield samples
    finally:
        stop.set()
        thread.join()
        samples.append(size())


def measure(url, dbfile, engine, size):
    config = _alembic_config(url)
    run_migrations(url)
    command.downgrade(config, "1abdc2e1a5b7")
    with orm_writable(engine, seed_printers=True), Session(engine) as session:
        models = [build_model(session, f"Part {i}") for i in range(10)]
        files = [build_file(session, m) for m in models]
        printers = [
            stored_id(build_printer(session, name=f"Printer {i}")) for i in range(10)
        ]
        source = stored_id(build_provenance_source(session, models[0]))
        connection = session.connection()
        start = utcnow() - timedelta(minutes=size)
        for offset in range(0, size, 1000):
            indices = range(offset, min(offset + 1000, size))
            connection.execute(
                insert(PrintJob),
                list(print_history_rows(files, printers, indices, start)),
            )
            connection.execute(
                insert(ProvenanceCapture),
                [
                    dict(
                        provenance_source_id=source,
                        captured_at=start + timedelta(minutes=i),
                        adapter_version="synthetic",
                        snapshot_sha256=f"{i:064x}",
                        snapshot_json='{"source":"synthetic"}',
                    )
                    for i in indices
                    if i % 5 == 0
                ],
            )
        session.commit()
    if engine.name == "sqlite":
        # A connection reused from seeding can return SQLITE_LOCKED at the
        # checkpoint even after commit. Start the measurement on a fresh one.
        engine.dispose()
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as monitor:
        if engine.name == "postgresql":
            before = monitor.exec_driver_sql(
                "SELECT pg_current_wal_insert_lsn()::text, pg_database_size(current_database())"
            ).one()
        else:
            assert (
                monitor.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() == "wal"
            )
            checkpoint = monitor.exec_driver_sql(
                "PRAGMA wal_checkpoint(TRUNCATE)"
            ).one()
            assert tuple(checkpoint) == (0, 0, 0), checkpoint
        with disk_samples(dbfile) as samples:
            started = perf_counter()
            run_migrations(url)
            seconds = perf_counter() - started
        if engine.name == "postgresql":
            wal, total = monitor.exec_driver_sql(
                "SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(), %s), pg_database_size(current_database())",
                (before[0],),
            ).one()
            print(
                engine.name,
                "database bytes before/after",
                before[1],
                total,
                "cluster WAL bytes",
                wal,
            )
        else:
            print(
                engine.name,
                "main+journal+WAL bytes before/peak/after",
                samples[0],
                max(samples),
                samples[-1],
            )
        for table, count in (
            ("print_jobs", size),
            ("provenance_captures", (size + 4) // 5),
        ):
            assert (
                monitor.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one()
                == count
            )
        assert schema_is_current(url)
        print(
            engine.name,
            size,
            "jobs, index upgrade seconds",
            round(seconds, 3),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=["restart", "indexes"])
    parser.add_argument("--size", type=int, default=50000)
    parser.add_argument(
        "--engine", choices=["sqlite", "postgresql", "both"], default="both"
    )
    args = parser.parse_args()
    try:
        for name in (
            ("sqlite", "postgresql") if args.engine == "both" else (args.engine,)
        ):
            with TemporaryDirectory() as temp:
                root = Path(temp)
                dbfile = root / "vault.db"
                url = (
                    f"sqlite:///{dbfile}"
                    if name == "sqlite"
                    else fresh_postgres_database("rehearsal")
                )
                engine = create_engine(normalize_database_url(url))
                try:
                    if args.scenario == "restart":
                        restart(url, root, engine)
                    else:
                        measure(url, dbfile, engine, args.size)
                finally:
                    engine.dispose()
    finally:
        shutdown_containers()
