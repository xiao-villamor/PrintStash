"""Remembering start options changes no existing job, and forgetting them loses none."""

from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "af7786d70197"
REVISION = "43d33c8cad03"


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
        fresh_postgres_database("start_options")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'start-options.sqlite'}"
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
            path="cube.gcode.3mf",
            original_filename="cube.gcode.3mf",
            file_type="GCODE",
            version=1,
            sha256="0" * 64,
        )
        seed_schema_row(
            connection, "print_jobs", id=1, file_id=1, model_id=1, state="QUEUED"
        )
    try:
        yield Vault(engine, url)
    finally:
        engine.dispose()


def _write(engine: Engine, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement))


def _rows(engine: Engine, statement: str) -> list[tuple]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(statement))]


_JOBS = "SELECT id, state FROM print_jobs"
_OPTIONS = "SELECT job_id, option FROM print_job_start_options"
_CHOOSE = "INSERT INTO print_job_start_options (job_id, option, enabled) VALUES "


class TestStartOptionsMigration:
    def test_upgrade_leaves_every_option_of_a_queued_job_to_the_printer(
        self, vault: Vault
    ) -> None:
        command.upgrade(_alembic_config(vault.url), REVISION)
        assert _rows(vault.engine, _JOBS) == [(1, "QUEUED")]
        assert _rows(vault.engine, _OPTIONS) == []

    def test_downgrade_keeps_a_queued_job_without_its_options(
        self, vault: Vault
    ) -> None:
        config = _alembic_config(vault.url)
        command.upgrade(config, REVISION)
        _write(vault.engine, _CHOOSE + "(1, 'timelapse', true)")
        command.downgrade(config, PREVIOUS)
        assert _rows(vault.engine, _JOBS) == [(1, "QUEUED")]
        command.upgrade(config, REVISION)
        assert _rows(vault.engine, _OPTIONS) == []

    @pytest.mark.parametrize(
        "row",
        [
            pytest.param("(1, 'vibration', true)", id="an-unknown-option"),
            pytest.param("(1, 'timelapse', NULL)", id="a-choice-without-a-value"),
        ],
    )
    def test_upgrade_refuses_an_impossible_choice(self, vault: Vault, row: str) -> None:
        command.upgrade(_alembic_config(vault.url), REVISION)
        with pytest.raises(IntegrityError):
            _write(vault.engine, _CHOOSE + row)
