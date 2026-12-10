"""The enqueue identity migration preserves print history across upgrades."""

import pytest
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from alembic import command
from app.db.models import PrintJob, PrintJobState
from tests.factories import build_file, build_model, build_print_job
from tests.factories.migration_rows import orm_writable
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

PARENT = "d05495d214f2"
REVISION = "1abdc2e1a5b7"


@pytest.fixture
def migrated_database(tmp_path):
    url = f"sqlite:///{tmp_path / 'print-jobs.sqlite'}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, REVISION)
    engine = create_engine(url)
    try:
        yield config, engine
    finally:
        engine.dispose()


class TestPrintEnqueueRequestMigration:
    def test_upgrades_existing_jobs_without_request_identities(self, migrated_database):
        config, engine = migrated_database
        with orm_writable(engine), Session(engine) as session:
            artifact = build_file(
                session, build_model(session), filename="legacy.gcode"
            )
            job = build_print_job(session, artifact, state=PrintJobState.COMPLETED)
            job_id = job.id

        command.downgrade(config, PARENT)
        command.upgrade(config, REVISION)

        # Read through today's model, which maps columns added after REVISION.
        with orm_writable(engine), Session(engine) as session:
            upgraded = session.get(PrintJob, job_id)
            assert upgraded is not None
            assert upgraded.state is PrintJobState.COMPLETED
            assert upgraded.enqueue_request_key is None

    def test_request_identity_is_unique_on_upgraded_database(self, migrated_database):
        _, engine = migrated_database
        with orm_writable(engine), Session(engine) as session:
            artifact = build_file(
                session, build_model(session), filename="queued.gcode"
            )
            receipt = {
                "enqueue_request_key": "a" * 64,
                "enqueue_request_fingerprint": "b" * 64,
            }
            build_print_job(session, artifact, **receipt)
            with pytest.raises(IntegrityError):
                build_print_job(session, artifact, **receipt)
