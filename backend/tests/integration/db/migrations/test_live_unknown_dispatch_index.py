"""The live dispatch index upgrades real history without rewriting job outcomes."""

import pytest
from sqlalchemy import inspect
from sqlmodel import Session, create_engine, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import Printer, PrintJob, PrintJobState
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories import build_file, build_model, build_print_job, build_printer
from tests.factories.migration_rows import orm_writable

_BEFORE = "607732bccdaa"
_INDEX = "ix_print_jobs_live_unknown_dispatch"


class TestDispatchIndexUpgrade:
    @pytest.mark.parametrize(
        "postgres", [False, pytest.param(True, marks=pytest.mark.postgres)]
    )
    def test_round_trip_preserves_existing_failure_records(self, tmp_path, postgres):
        url = (
            fresh_postgres_database("live_unknown_dispatch")
            if postgres
            else f"sqlite:///{tmp_path / 'vault.db'}"
        )
        run_migrations(url)
        config = _alembic_config(url)
        command.downgrade(config, _BEFORE)
        engine = create_engine(normalize_database_url(url))
        try:
            with orm_writable(engine), Session(engine) as session:
                printer = build_printer(session)
                artifact = build_file(session, build_model(session))
                unknown = build_print_job(
                    session,
                    artifact,
                    printer=printer,
                    state=PrintJobState.FAILED,
                    error=DISPATCH_OUTCOME_UNKNOWN,
                )
                ordinary = build_print_job(
                    session,
                    artifact,
                    printer=printer,
                    state=PrintJobState.FAILED,
                    error="provider_job_disappeared",
                )
                expected = [(unknown.id, unknown.error), (ordinary.id, ordinary.error)]

            for revision in ("head", _BEFORE, "head"):
                if revision == "head":
                    command.upgrade(config, "head")
                else:
                    command.downgrade(config, _BEFORE)
                indexes = {
                    index["name"] for index in inspect(engine).get_indexes("print_jobs")
                }
                assert (_INDEX in indexes) == (revision == "head")
                assert "ix_print_jobs_live_failures" in indexes
                with Session(engine) as session:
                    if revision == "head":
                        assert session.exec(select(Printer.connect_binding)).all() == [
                            None
                        ]
                        assert session.exec(
                            select(PrintJob.connect_operation)
                        ).all() == [None, None]
                    assert (
                        session.exec(
                            select(PrintJob.id, PrintJob.error)
                            .where(PrintJob.state == PrintJobState.FAILED)
                            .order_by(PrintJob.id)
                        ).all()
                        == expected
                    )
        finally:
            engine.dispose()
