"""A detector saved before the model existed keeps working, and can go back."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

REVISION = "1428600f535f"
PREVIOUS = "39130261b4b6"
SERVER = (
    "INSERT INTO failure_detector (id, url, photo_base_url, updated_at) VALUES "
    "(1, 'http://obico-ml:3333', 'http://printstash:3000', CURRENT_TIMESTAMP)"
)
MODEL = (
    "INSERT INTO failure_detector (id, kind, updated_at) "
    "VALUES (1, 'model', CURRENT_TIMESTAMP)"
)
JOB = (
    "INSERT INTO jobs (id, kind, subject_key, priority, state, status_json, "
    "execution_epoch, attempts, resubmits, created_at, updated_at) VALUES "
    "('one', 'printing.failure_model', 'failure-model', 'interactive', 'completed', "
    "'{}', 'epoch', 1, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'vault.sqlite'}")
    return config


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{tmp_path / 'vault.sqlite'}")
    yield engine
    engine.dispose()


def run(engine: Engine, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement))


def rows(engine: Engine, query: str) -> list[tuple]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(query))]


class TestUpgrade:
    def test_a_saved_detector_is_a_server(self, config: Config, engine: Engine) -> None:
        command.upgrade(config, PREVIOUS)
        run(engine, SERVER)

        command.upgrade(config, REVISION)

        assert rows(engine, "SELECT kind, url FROM failure_detector") == [
            ("server", "http://obico-ml:3333")
        ]

    def test_a_model_has_no_address(self, config: Config, engine: Engine) -> None:
        command.upgrade(config, REVISION)
        run(engine, MODEL)

        with pytest.raises(IntegrityError):
            run(engine, "UPDATE failure_detector SET url = 'http://obico-ml:3333'")


class TestDowngrade:
    def test_forgets_the_model(self, config: Config, engine: Engine) -> None:
        command.upgrade(config, REVISION)
        run(engine, MODEL)
        run(engine, JOB)

        command.downgrade(config, PREVIOUS)

        assert rows(engine, "SELECT id FROM failure_detector") == []
        assert rows(engine, "SELECT id FROM jobs") == []

    def test_keeps_a_server(self, config: Config, engine: Engine) -> None:
        command.upgrade(config, PREVIOUS)
        run(engine, SERVER)
        command.upgrade(config, REVISION)

        command.downgrade(config, PREVIOUS)

        assert rows(engine, "SELECT url FROM failure_detector") == [
            ("http://obico-ml:3333",)
        ]
