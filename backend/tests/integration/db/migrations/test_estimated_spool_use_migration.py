"""Existing receipts stay measurements, and an older version never sees an estimate."""

from datetime import datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from alembic import command
from app.db.models import JobKind
from app.db.models.spool_consumption import (
    SpoolConsumptionBasis,
    SpoolConsumptionReason,
)
from tests.factories import build_job
from tests.factories.ops import build_spool_consumption_receipt
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

BEFORE = "abe3b1e0eac2"
AFTER = "74c685cdd152"
FINISHED = datetime(2026, 12, 1)
OLD_RECEIPT = """
    INSERT INTO spool_consumption_receipts
        (print_job_id, printer_id, printer_name, spool_id, grams, state, reason,
         finished_at, settings_epoch, settings_version, edit_version, created_at)
    VALUES (1, 1, 'Voron', 7, 12.5, 'applied', 'applied',
            '2026-12-01', 'epoch', 1, 1, '2026-12-01')
"""


@pytest.fixture
def migrated(tmp_path: Path):
    url = f"sqlite:///{tmp_path / 'estimated-use.sqlite'}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, BEFORE)
    engine = create_engine(url)
    try:
        yield config, engine
    finally:
        engine.dispose()


def _rows(engine, statement: str) -> list[tuple]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(statement))]


class TestEstimatedSpoolUseMigration:
    def test_upgrade_keeps_a_receipt_as_a_measurement(self, migrated) -> None:
        config, engine = migrated
        with engine.begin() as connection:
            connection.execute(text(OLD_RECEIPT))

        command.upgrade(config, AFTER)

        assert _rows(
            engine, "SELECT spool_id, grams, basis FROM spool_consumption_receipts"
        ) == [(7, 12.5, "measured")]

    def test_upgrade_keeps_every_trigger(self, migrated) -> None:
        config, engine = migrated
        triggers = "SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name"
        before = _rows(engine, triggers)

        command.upgrade(config, AFTER)

        assert before
        assert _rows(engine, triggers) == before

    @pytest.mark.parametrize(
        "change", ["spool_id = NULL", "feed_key = 'ams:0:1'", "fed_spans = '[]'"]
    )
    def test_upgrade_refuses_an_unknown_tray_on_a_measurement(
        self, migrated, change: str
    ) -> None:
        config, engine = migrated
        with engine.begin() as connection:
            connection.execute(text(OLD_RECEIPT))
        command.upgrade(config, AFTER)

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(text(f"UPDATE spool_consumption_receipts SET {change}"))

    def test_a_downgraded_receipt_needs_its_spool_again(self, migrated) -> None:
        config, engine = migrated
        with engine.begin() as connection:
            connection.execute(text(OLD_RECEIPT))
        command.upgrade(config, AFTER)
        command.downgrade(config, BEFORE)

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text("UPDATE spool_consumption_receipts SET spool_id = NULL")
            )

    def test_downgrade_drops_only_the_estimates(self, migrated) -> None:
        config, engine = migrated
        command.upgrade(config, AFTER)
        with Session(engine) as session:
            build_spool_consumption_receipt(
                session, 1, finished_at=FINISHED, spool_id=7
            )
            build_spool_consumption_receipt(
                session,
                1,
                finished_at=FINISHED,
                spool_id=8,
                basis=SpoolConsumptionBasis.ESTIMATED,
            )
            build_spool_consumption_receipt(
                session,
                1,
                finished_at=FINISHED,
                spool_id=None,
                feed_key="ams:0:1",
                reason=SpoolConsumptionReason.SPOOL_NOT_CHOSEN,
                basis=SpoolConsumptionBasis.ESTIMATED,
            )
            build_job(session, kind=JobKind.PRINTING_SPOOL_ESTIMATE)
            build_job(session, kind=JobKind.PRINTING_FINISH_PHOTO)

        command.downgrade(config, BEFORE)

        assert _rows(engine, "SELECT spool_id FROM spool_consumption_receipts") == [
            (7,)
        ]
        assert _rows(engine, "SELECT kind FROM jobs") == [("printing.finish_photo",)]
