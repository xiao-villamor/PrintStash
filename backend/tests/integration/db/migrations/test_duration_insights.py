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
    def test_round_trip_preserves_the_finding_without_derived_buckets(
        self, dialect, tmp_path
    ):
        from datetime import UTC, datetime, timedelta

        from sqlmodel import select

        from app.db.models import InsightFinding, InsightKind
        from app.modules.analytics.catalog_findings import reconcile_catalog
        from app.modules.analytics.insight_buckets import InsightDay
        from app.modules.analytics.insight_catalog import (
            ComparisonFinding,
            InsightComparison,
        )
        from app.modules.analytics.operational_insights import OperationalEvaluation
        from tests.factories import build_printer

        url = (
            f"sqlite:///{tmp_path / 'evidence.db'}"
            if dialect == "sqlite"
            else fresh_postgres_database("insight_evidence")
        )
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        try:
            through = datetime(2026, 6, 1, tzinfo=UTC)
            with Session(engine) as session:
                printer = build_printer(session)
                comparison = InsightComparison(
                    InsightKind.PRINTER_DEGRADATION,
                    printer.id,
                    None,
                    "",
                    40,
                    35,
                    40,
                    2,
                    (InsightDay(through.date() - timedelta(days=1), 40, 35),),
                )
                reconcile_catalog(
                    session,
                    through,
                    [ComparisonFinding(comparison, 0.001)],
                    OperationalEvaluation(frozenset(), []),
                )
                session.commit()
                before = session.exec(select(InsightFinding)).one()
                identity = before.id
                assert before.daily_evidence

            command.downgrade(_alembic_config(url), "447f311f7ae8")
            run_migrations(url)

            with Session(engine) as session:
                after = session.exec(select(InsightFinding)).one()
                assert (after.id, after.n, after.flagged) == (identity, 40, 35)
                assert after.daily_evidence is None
        finally:
            engine.dispose()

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
        if dialect == "postgresql":
            run_migrations(url)
            command.downgrade(config, _PREVIOUS)
        else:
            command.upgrade(config, _PREVIOUS)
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

    def test_catalogue_downgrade_preserves_duration_evidence(self, tmp_path):
        from datetime import UTC, datetime

        from sqlalchemy import text

        from app.db.models import InsightDirection, InsightKind
        from app.modules.analytics.catalog_findings import reconcile_catalog
        from app.modules.analytics.insight_catalog import (
            ComparisonFinding,
            InsightComparison,
        )
        from app.modules.analytics.insight_statistics import (
            DurationFinding,
            PrinterCohort,
        )
        from app.modules.analytics.insights import reconcile_duration
        from app.modules.analytics.operational_insights import OperationalEvaluation
        from tests.factories import build_filament_profile, build_printer

        url = f"sqlite:///{tmp_path / 'vault.db'}"
        run_migrations(url)
        engine = create_engine(url)
        try:
            with Session(engine) as session:
                printer = build_printer(session)
                profile = build_filament_profile(session)
                through = datetime(2026, 6, 1, tzinfo=UTC)
                reconcile_duration(
                    session,
                    through,
                    [
                        DurationFinding(
                            PrinterCohort(printer.id, profile.id, "OrcaSlicer"),
                            InsightDirection.SLOWER,
                            40,
                            35,
                            40,
                            5,
                            1.2,
                            0.001,
                        )
                    ],
                )
                comparison = InsightComparison(
                    InsightKind.PRINTER_DEGRADATION, printer.id, None, "", 40, 35, 40, 2
                )
                reconcile_catalog(
                    session,
                    through,
                    [ComparisonFinding(comparison, 0.001)],
                    OperationalEvaluation(frozenset(), []),
                )
                session.commit()
            config = _alembic_config(url)
            command.downgrade(config, "2401b43ad003")
            with engine.connect() as connection:
                assert connection.execute(
                    text("SELECT kind, n, duration_factor FROM insight_findings")
                ).all() == [("duration_drift", 40, 1.2)]
            run_migrations(url)
            with engine.connect() as connection:
                assert connection.execute(
                    text("SELECT kind, n, duration_factor FROM insight_findings")
                ).all() == [("duration_drift", 40, 1.2)]
        finally:
            engine.dispose()
