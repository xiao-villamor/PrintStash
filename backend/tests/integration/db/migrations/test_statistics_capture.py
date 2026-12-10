"""Install Statistics capture on a vault with existing print history."""

from sqlalchemy import create_engine
from sqlmodel import Session

from alembic import command
from app.db.migrate import _alembic_config
from app.db.models import AnalyticsChange, AnalyticsFactKind
from app.modules.analytics.duckdb_projection import connect, rebuild_print_projection
from tests.factories.analytics import build_statistics_vault
from tests.factories.migration_rows import orm_writable

_PREVIOUS = "d7f8ea80c58d"


class TestStatisticsCaptureMigration:
    def test_recovers_existing_dimensions(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'vault.db'}"
        config = _alembic_config(url)
        command.upgrade(config, _PREVIOUS)
        engine = create_engine(url)
        try:
            with orm_writable(engine), Session(engine) as session:
                vault = build_statistics_vault(session)
                job_id, model_id = vault.manual.id, vault.model.id

            command.upgrade(config, "dd34304ada5b")
            with Session(engine) as session:
                assert (
                    session.get_one(
                        AnalyticsChange, (AnalyticsFactKind.PRINT_JOB, job_id)
                    ).revision
                    == 1
                )
            command.upgrade(config, "head")
            projection = tmp_path / "report.duckdb"
            with Session(engine) as session:
                rebuild_print_projection(session, projection)

            with connect(projection) as analytics:
                assert analytics.execute(
                    "SELECT id, revision FROM analytics_model WHERE present"
                ).fetchall() == [(model_id, 0)]
        finally:
            engine.dispose()

    def test_downgrade_restores_legacy_capture(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'vault.db'}"
        config = _alembic_config(url)
        command.upgrade(config, "dd34304ada5b")
        engine = create_engine(url)
        try:
            with orm_writable(engine), Session(engine) as session:
                vault = build_statistics_vault(session)
                job_id, model_id = vault.manual.id, vault.model.id
                assert (
                    session.get(AnalyticsChange, (AnalyticsFactKind.MODEL, model_id))
                    is not None
                )

            command.downgrade(config, _PREVIOUS)
            # Today's model maps columns added after _PREVIOUS.
            with orm_writable(engine), Session(engine) as session:
                assert (
                    session.get(AnalyticsChange, (AnalyticsFactKind.MODEL, model_id))
                    is None
                )
                job = session.get_one(type(vault.manual), job_id)
                job.cost = 9
                session.commit()
                assert (
                    session.get_one(
                        AnalyticsChange, (AnalyticsFactKind.PRINT_JOB, job_id)
                    ).revision
                    == 2
                )
        finally:
            engine.dispose()
