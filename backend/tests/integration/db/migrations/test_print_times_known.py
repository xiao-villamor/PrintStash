"""Old prints keep their times. Only stated times become known after the upgrade."""

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import pytest
from sqlalchemy import Engine, inspect, text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "933f47821348"
REVISION = "d9bb5013839b"
BEGAN = datetime(2026, 1, 1, 8)
ENDED = datetime(2026, 1, 3, 8)

PRINTS = [
    (1, "vault", BEGAN, ENDED),
    (2, "external", BEGAN, ENDED),
    (3, "printer_history", BEGAN, ENDED),
    (4, "manual", BEGAN, ENDED),
    (5, "printer_history", BEGAN, None),
    (6, "manual", None, ENDED),
]
_JOBS = "SELECT id, source, started_at, finished_at FROM print_jobs ORDER BY id"
_ATTEMPTS = (
    "SELECT id, source, started_at, finished_at FROM production_attempts ORDER BY id"
)


class Vault(NamedTuple):
    engine: Engine
    url: str


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def vault(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Vault]:
    url = (
        fresh_postgres_database("print_times")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'print-times.sqlite'}"
    )
    run_migrations(url)
    command.downgrade(_alembic_config(url), PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        seed_schema_row(
            connection, "models", id=1, name="Cube", slug="cube", hash="cube"
        )
        seed_schema_row(
            connection,
            "design_versions",
            id=1,
            model_id=1,
            number=1,
            origin="created",
        )
        seed_schema_row(
            connection,
            "files",
            id=1,
            model_id=1,
            design_version_id=1,
            path="cube.gcode",
            original_filename="cube.gcode",
            file_type="GCODE",
            version=1,
            sha256="0" * 64,
        )
        for number, source, started_at, finished_at in PRINTS:
            times = {"started_at": started_at, "finished_at": finished_at}
            seed_schema_row(
                connection,
                "print_jobs",
                id=number,
                file_id=1,
                model_id=1,
                state="COMPLETED",
                source=source,
                **times,
            )
            seed_schema_row(
                connection,
                "production_attempts",
                id=number,
                job_id=number,
                historical_job_id=number,
                ordinal=1,
                file_id=1,
                model_id=1,
                remote_filename="cube.gcode",
                source=source,
                state="completed",
                progress=1.0,
                **times,
            )
    try:
        yield Vault(engine, url)
    finally:
        engine.dispose()


def _rows(engine: Engine, statement: str) -> list[tuple]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(statement))]


def _triggers(engine: Engine) -> set[tuple]:
    return set(
        _rows(
            engine,
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            if engine.dialect.name == "sqlite"
            else "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal",
        )
    )


class TestUpgrade:
    def test_only_stated_times_become_known(self, vault: Vault) -> None:
        command.upgrade(_alembic_config(vault.url), REVISION)

        known = "SELECT id, start_time_known, finish_time_known FROM print_jobs"
        assert {
            number: (bool(start), bool(finish))
            for number, start, finish in _rows(vault.engine, known)
        } == {
            1: (False, False),
            2: (False, False),
            3: (True, True),
            4: (True, True),
            5: (True, False),
            6: (False, True),
        }

    def test_an_old_attempt_nobody_vouched_for_has_no_answer(
        self, vault: Vault
    ) -> None:
        command.upgrade(_alembic_config(vault.url), REVISION)

        known = "SELECT id, elapsed_known FROM production_attempts"
        assert {
            number: None if answer is None else bool(answer)
            for number, answer in _rows(vault.engine, known)
        } == {1: None, 2: None, 3: True, 4: True, 5: None, 6: None}

    def test_preserves_recorded_times_with_their_triggers(self, vault: Vault) -> None:
        before = _rows(vault.engine, _JOBS), _rows(vault.engine, _ATTEMPTS)
        triggers = _triggers(vault.engine)

        command.upgrade(_alembic_config(vault.url), REVISION)

        assert (_rows(vault.engine, _JOBS), _rows(vault.engine, _ATTEMPTS)) == before
        assert triggers and _triggers(vault.engine) == triggers


class TestDowngrade:
    def test_removes_only_what_the_upgrade_added(self, vault: Vault) -> None:
        config = _alembic_config(vault.url)
        before = _rows(vault.engine, _JOBS), _rows(vault.engine, _ATTEMPTS)
        command.upgrade(config, REVISION)

        command.downgrade(config, PREVIOUS)

        assert (_rows(vault.engine, _JOBS), _rows(vault.engine, _ATTEMPTS)) == before
        columns = {
            column["name"]
            for table in ("print_jobs", "production_attempts")
            for column in inspect(vault.engine).get_columns(table)
        }
        assert not columns & {"start_time_known", "finish_time_known", "elapsed_known"}
