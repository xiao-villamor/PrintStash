"""Jobs from before the upgrade keep their facts and claim no evidence they lack."""

from datetime import datetime

import pytest
from printstash_core.printers import LastRun
from sqlalchemy import inspect, text
from sqlmodel import Session, create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import PrintJob, PrintJobState
from app.db.url import normalize_database_url
from app.modules.printing import start_evidence
from tests.containers import fresh_postgres_database
from tests.factories import build_file, build_model, build_print_job, build_printer

_BEFORE = "cba9002ba2e7"
_COLUMN = "last_run_before_start"
_FACTS = text(
    "SELECT id, state, remote_filename, start_requested_at, start_confirmed_at"
    " FROM print_jobs ORDER BY id"
)


class TestRunBeforeStartUpgrade:
    @pytest.mark.parametrize(
        "postgres", [False, pytest.param(True, marks=pytest.mark.postgres)]
    )
    def test_an_unanswered_start_survives_the_upgrade_without_evidence(
        self, tmp_path, postgres
    ):
        url = (
            fresh_postgres_database("run_before_start")
            if postgres
            else f"sqlite:///{tmp_path / 'vault.db'}"
        )
        run_migrations(url)
        config = _alembic_config(url)
        engine = create_engine(normalize_database_url(url))
        try:
            requested = datetime(2026, 12, 1, 10, 0)
            with Session(engine) as session:
                printer = build_printer(session)
                artifact = build_file(session, build_model(session))
                ids = [
                    build_print_job(
                        session,
                        artifact,
                        printer=printer,
                        state=state,
                        start_requested_at=requested,
                    ).id
                    for state in (PrintJobState.UPLOADING, PrintJobState.STARTED)
                ]
            with engine.connect() as connection:
                expected = connection.execute(_FACTS).all()

            command.downgrade(config, _BEFORE)
            columns = {row["name"] for row in inspect(engine).get_columns("print_jobs")}
            assert _COLUMN not in columns
            command.upgrade(config, "head")

            with engine.connect() as connection:
                assert connection.execute(_FACTS).all() == expected
            last_run = LastRun("complete", "cube.gcode", "00000A", 1_700_000_000.25)
            with Session(engine) as session:
                old, new = (session.get_one(PrintJob, job_id) for job_id in ids)
                assert start_evidence.last_run_before(old) is None
                new.last_run_before_start = {
                    "state": last_run.state,
                    "filename": last_run.filename,
                    "run_id": last_run.run_id,
                    "started_at": last_run.started_at,
                    "history_empty": False,
                }
                session.add(new)
                session.commit()
                session.expire_all()
                assert start_evidence.last_run_before(new) == last_run
        finally:
            engine.dispose()
