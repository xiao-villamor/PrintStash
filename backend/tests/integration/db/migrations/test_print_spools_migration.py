"""Adding print spool snapshots preserves existing one-spool jobs."""

from sqlalchemy import create_engine, text

from alembic import command
from app.db.migrate import _alembic_config
from tests.factories.migration_rows import seed_schema_row


class TestSpoolSnapshotMigration:
    def test_upgrades_legacy_single_spool(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'print-spools.sqlite'}"
        config = _alembic_config(url)
        command.upgrade(config, "71d58707672e")
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                seed_schema_row(connection, "models", id=101)
                seed_schema_row(connection, "files", id=102, model_id=101)
                seed_schema_row(
                    connection,
                    "print_jobs",
                    id=103,
                    file_id=102,
                    model_id=101,
                    spool_id=7,
                    spool_name="Blue PLA",
                )
            command.upgrade(config, "64d83252702c")
            with engine.connect() as connection:
                result = connection.execute(
                    text(
                        "SELECT spool_id, spool_name, planned_spools, reported_spools FROM print_jobs"
                    )
                ).one()

            assert tuple(result) == (7, "Blue PLA", None, None)
        finally:
            engine.dispose()

    def test_downgrade_keeps_statistics_trigger(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'downgrade-spools.sqlite'}"
        config = _alembic_config(url)
        command.upgrade(config, "64d83252702c")

        command.downgrade(config, "71d58707672e")

        engine = create_engine(url)
        try:
            with engine.connect() as connection:
                names = connection.execute(
                    text("SELECT name FROM sqlite_schema WHERE type='trigger'")
                )
                assert "ps_statistics_metadata_v2_insert" in names.scalars().all()
        finally:
            engine.dispose()
