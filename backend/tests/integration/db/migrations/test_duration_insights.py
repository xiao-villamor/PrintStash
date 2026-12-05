"""Add durable insight findings to a populated vault without losing existing work."""

import pytest
from sqlalchemy import create_engine, inspect
from sqlmodel import Session

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import Job, JobKind, JobState
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.ops import build_job

_PREVIOUS = "02fcf2096239"


class TestDurationInsightsMigration:
    @pytest.mark.parametrize(
        "dialect", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
    )
    def test_round_trip_preserves_existing_jobs(self, dialect, tmp_path):
        url = (
            f"sqlite:///{tmp_path / 'vault.db'}"
            if dialect == "sqlite"
            else fresh_postgres_database("duration_insights")
        )
        config = _alembic_config(url)
        run_migrations(url)
        command.downgrade(config, _PREVIOUS)
        engine = create_engine(normalize_database_url(url))
        try:
            with Session(engine) as session:
                previous = build_job(
                    session, kind=JobKind.ANALYTICS_PROJECT, state=JobState.COMPLETED
                ).id
            run_migrations(url)
            with Session(engine) as session:
                assert session.get_one(Job, previous).kind is JobKind.ANALYTICS_PROJECT
                scheduled = build_job(session, kind=JobKind.ANALYTICS_INSIGHTS).id
            command.downgrade(config, _PREVIOUS)
            with Session(engine) as session:
                assert session.get_one(Job, previous).kind is JobKind.ANALYTICS_PROJECT
                assert session.get(Job, scheduled) is None
            assert not inspect(engine).has_table("insight_findings")
        finally:
            engine.dispose()
