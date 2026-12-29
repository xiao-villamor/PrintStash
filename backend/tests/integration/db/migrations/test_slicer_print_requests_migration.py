"""Adding slicer prints rebuilds the jobs table, so earlier Jobs must survive."""

from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

BEFORE = "39a518949a92"
AFTER = "af7786d70197"
ADD_JOB = text("""
    INSERT INTO jobs (id, kind, subject_key, priority, state, status_json,
        execution_epoch, attempts, resubmits, created_at, updated_at)
    VALUES (:id, :kind, :id, 'interactive', 'queued', '{}', 'epoch', 0, 0,
        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
""")


class TestSlicerPrintRequestsUpgrade:
    def test_keeps_earlier_jobs_beside_the_new_kind(self, tmp_path: Path) -> None:
        url = f"sqlite:///{tmp_path / 'slicer-prints.sqlite'}"
        config = Config(str(ALEMBIC_INI))
        config.set_main_option("script_location", str(ALEMBIC_DIR))
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, BEFORE)
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(ADD_JOB, {"id": "old", "kind": "ingestion.upload"})

            command.upgrade(config, AFTER)

            with engine.begin() as connection:
                connection.execute(
                    ADD_JOB, {"id": "new", "kind": "printing.slicer_queue"}
                )
                kinds = connection.execute(
                    text("SELECT id, kind FROM jobs ORDER BY id")
                ).all()
            assert [tuple(row) for row in kinds] == [
                ("new", "printing.slicer_queue"),
                ("old", "ingestion.upload"),
            ]
        finally:
            engine.dispose()
