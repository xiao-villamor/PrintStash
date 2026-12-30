"""A service may go without a note, and Statistics still hears about each one.

SQLite drops a table's triggers when a migration rebuilds it. Without them a
service recorded after the upgrade would never reach Statistics.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

REVISION = "717fedfefed1"
PREVIOUS = "8ed0949daf44"
PRINTER = (
    "INSERT INTO printers (id, name, moonraker_url, status, provider, created_at,"
    " updated_at) VALUES (1, 'Voron', 'http://voron.local', 'offline', 'moonraker',"
    " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
)
SERVICE = (
    "INSERT INTO printer_maintenance_logs (id, printer_id, performed_at, category,"
    " note, created_at, updated_at) VALUES ({id}, 1, CURRENT_TIMESTAMP, 'nozzle',"
    " {note}, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
)
NOTES = "SELECT id, note FROM printer_maintenance_logs ORDER BY id"
TRIGGERS = (
    "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
    " AND tbl_name = 'printer_maintenance_logs' ORDER BY name"
)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'vault.sqlite'}")
    return config


@pytest.fixture
def engine(config: Config, tmp_path: Path) -> Iterator[Engine]:
    command.upgrade(config, PREVIOUS)
    engine = create_engine(f"sqlite:///{tmp_path / 'vault.sqlite'}")
    run(engine, PRINTER, SERVICE.format(id=1, note="'0.4 hardened'"))
    yield engine
    engine.dispose()


def run(engine: Engine, *statements: str) -> None:
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def rows(engine: Engine, query: str) -> list[tuple]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(query))]


class TestUpgrade:
    def test_keeps_the_note_of_an_earlier_service(
        self, config: Config, engine: Engine
    ) -> None:
        command.upgrade(config, REVISION)
        run(engine, SERVICE.format(id=2, note="NULL"))

        assert rows(engine, NOTES) == [(1, "0.4 hardened"), (2, None)]

    def test_keeps_the_triggers_that_feed_statistics(
        self, config: Config, engine: Engine
    ) -> None:
        before = rows(engine, TRIGGERS)
        assert len(before) == 3

        command.upgrade(config, REVISION)

        assert rows(engine, TRIGGERS) == before

    @pytest.mark.parametrize("values", ["('paint', 10)", "('belts', 0)"])
    def test_refuses_an_interval_nothing_can_count(
        self, config: Config, engine: Engine, values: str
    ) -> None:
        command.upgrade(config, REVISION)

        with pytest.raises(IntegrityError):
            run(
                engine,
                f"INSERT INTO maintenance_intervals (care, print_hours) VALUES {values}",
            )


class TestDowngrade:
    def test_gives_a_service_without_a_note_its_category(
        self, config: Config, engine: Engine
    ) -> None:
        triggers = rows(engine, TRIGGERS)
        command.upgrade(config, REVISION)
        run(engine, SERVICE.format(id=2, note="NULL"))

        command.downgrade(config, PREVIOUS)

        assert rows(engine, NOTES) == [(1, "0.4 hardened"), (2, "nozzle")]
        assert rows(engine, TRIGGERS) == triggers
