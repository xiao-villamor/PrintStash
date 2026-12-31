"""Upgrade populated SQLite and PostgreSQL vaults without rewriting print jobs."""

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import (
    AnalyticsChange,
    AnalyticsFactKind,
    FailureCategory,
    PrintFailure,
    PrintJob,
    PrintJobState,
)
from tests.containers import fresh_postgres_database
from tests.factories.analytics import build_statistics_vault
from tests.factories.migration_rows import orm_writable

_PREVIOUS = "dd34304ada5b"


class TestPrintFailureCategoriesMigration:
    @pytest.mark.parametrize(
        "dialect", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
    )
    def test_classifies_existing_prints_after_upgrade(self, dialect, tmp_path):
        url = (
            f"sqlite:///{tmp_path / 'vault.db'}"
            if dialect == "sqlite"
            else fresh_postgres_database("print_failures")
        )
        config = _alembic_config(url)
        if dialect == "postgresql":
            run_migrations(url)
            command.downgrade(config, _PREVIOUS)
        else:
            command.upgrade(config, _PREVIOUS)
        engine = create_engine(url)
        try:
            with orm_writable(engine, seed_printers=True), Session(engine) as session:
                vault = build_statistics_vault(session)
                job_id = vault.failed.id
                assert job_id is not None
            run_migrations(url)
            key = (AnalyticsFactKind.PRINT_JOB, job_id)
            with Session(engine) as session:
                assert session.get_one(PrintJob, job_id).state is PrintJobState.FAILED
                assert session.get(PrintFailure, job_id) is None
                baseline = session.get_one(AnalyticsChange, key).revision
                failure = PrintFailure(job_id=job_id, category=FailureCategory.ADHESION)
                session.add(failure)
                session.commit()
                assert session.get_one(AnalyticsChange, key).revision == baseline + 1
                failure.category = FailureCategory.CLOG
                session.flush()
                session.rollback()
                assert (
                    session.get_one(PrintFailure, job_id).category
                    is FailureCategory.ADHESION
                )
                assert session.get_one(AnalyticsChange, key).revision == baseline + 1
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.exec_driver_sql(
                    "UPDATE print_failures SET category = 'invalid'"
                )

            command.downgrade(config, _PREVIOUS)
            assert not inspect(engine).has_table("print_failures")
            # Today's model maps columns added after _PREVIOUS.
            with orm_writable(engine), Session(engine) as session:
                assert session.get_one(PrintJob, job_id).state is PrintJobState.FAILED
        finally:
            engine.dispose()
