"""Existing combined machine costs survive installation without fabricated usage."""

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command
from tests.factories.migration_rows import seed_schema_row
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI


class TestPrinterEnergyExpenses:
    def test_preserves_legacy_cost_without_fabricating_meter_evidence(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'prior.sqlite'}"
        config = Config(str(ALEMBIC_INI))
        config.set_main_option("script_location", str(ALEMBIC_DIR))
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, "60c4b5427194")
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                seed_schema_row(
                    connection,
                    "print_jobs",
                    id=17,
                    state="completed",
                    cost=1.65,
                    production_cost={"machine": 1.65, "currency": "EUR"},
                    remote_filename="part.gcode",
                    actual_duration_s=3600,
                )
                seed_schema_row(
                    connection,
                    "jobs",
                    id=19,
                    kind="ingestion.samples",
                    subject_key="legacy/19",
                    priority="interactive",
                    state="queued",
                    execution_epoch=1,
                    status_json="{}",
                )
                snapshot = text(
                    "SELECT id, cost, production_cost, energy_kwh FROM print_jobs"
                )
                prior = connection.execute(snapshot).one()
            command.upgrade(config, "d894076ee590")
            with engine.connect() as connection:
                assert connection.execute(snapshot).one() == prior
                assert (
                    connection.execute(
                        text("SELECT kind FROM jobs WHERE id=19")
                    ).scalar_one()
                    == "ingestion.samples"
                )
                for table in (
                    "production_attempts",
                    "energy_readings",
                    "attempt_receipts",
                ):
                    assert (
                        connection.execute(
                            text(f"SELECT count(*) FROM {table}")
                        ).scalar_one()
                        == 0
                    )
            command.downgrade(config, "60c4b5427194")
            with engine.connect() as connection:
                assert connection.execute(snapshot).one() == prior
                assert (
                    "printing.energy"
                    not in connection.execute(
                        text("SELECT sql FROM sqlite_master WHERE name='jobs'")
                    ).scalar_one()
                )
        finally:
            engine.dispose()
