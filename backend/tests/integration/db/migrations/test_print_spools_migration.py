"""Upgrading to per-attempt spools keeps every spool an attempt already named.

An attempt that named a spool keeps it, now as a whole-print plan with the
same label and filament, and still as its consumption spool. The database
holds the planned/reported split: a reported spool has a provider and no
tool, a plan names each tool once. A downgrade drops the new records and
leaves the attempt's own spool columns as they were.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "f11edbbc54ed"
REVISION = "fa4507a7874c"

_PLANNED = text(
    "SELECT print_job_id, role, tool_index, provider, spool_id, spool_name, "
    "spool_filament_id FROM print_job_spools ORDER BY print_job_id, id"
)


def _seed_attempt(connection, job_id: int, **spool: object) -> None:
    seed_schema_row(
        connection,
        "print_jobs",
        id=job_id,
        printer_id=1,
        file_id=1,
        model_id=1,
        remote_filename="clip.gcode",
        state="COMPLETED",
        **spool,
    )


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def upgraded(request, tmp_path: Path):
    url = (
        f"sqlite:///{tmp_path / 'print-spools.sqlite'}"
        if request.param == "sqlite"
        else fresh_postgres_database("print_spools")
    )
    config = _alembic_config(url)
    if request.param == "sqlite":
        command.upgrade(config, PREVIOUS)
    else:
        run_migrations(url)
        command.downgrade(config, PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        seed_schema_row(
            connection, "models", id=1, name="Clip", slug="clip", hash="a" * 64
        )
        seed_schema_row(
            connection,
            "files",
            id=1,
            model_id=1,
            path="clip.gcode",
            file_type="GCODE",
            original_filename="clip.gcode",
            sha256="a" * 64,
            version=1,
        )
        seed_schema_row(
            connection,
            "printers",
            id=1,
            name="Workshop",
            provider="MOONRAKER",
            status="READY",
        )
        _seed_attempt(
            connection, 1, spool_id=12, spool_name="PLA Red", spool_filament_id=4
        )
        _seed_attempt(connection, 2)
        _seed_attempt(connection, 3, spool_id=0, spool_name="placeholder")
    command.upgrade(config, REVISION)
    try:
        yield engine, config, request.param
    finally:
        engine.dispose()


def _insert_spool(engine: Engine, **values: object) -> None:
    row = {
        "print_job_id": 1,
        "tool_index": None,
        "provider": None,
        "spool_name": None,
        "spool_filament_id": None,
        **values,
    }
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO print_job_spools (print_job_id, role, tool_index, "
                "provider, spool_id, spool_name, spool_filament_id) VALUES "
                "(:print_job_id, :role, :tool_index, :provider, :spool_id, "
                ":spool_name, :spool_filament_id)"
            ),
            row,
        )


class TestUpgrade:
    def test_keeps_a_named_spool_as_a_whole_print_plan(self, upgraded) -> None:
        engine, _, dialect = upgraded

        with engine.connect() as connection:
            rows = connection.execute(_PLANNED).all()
            legacy = connection.execute(
                text("SELECT spool_id, spool_name FROM print_jobs WHERE id = 1")
            ).one()
            # PostgreSQL enforces foreign keys on write; SQLite is checked here.
            if dialect == "sqlite":
                assert not connection.execute(text("PRAGMA foreign_key_check")).all()

        assert [tuple(row) for row in rows] == [
            (1, "planned", None, None, 12, "PLA Red", 4)
        ]
        assert tuple(legacy) == (12, "PLA Red")

    def test_leaves_a_spool_id_that_was_never_a_spool(self, upgraded) -> None:
        engine, _, _ = upgraded

        with engine.connect() as connection:
            attempts = connection.execute(
                text("SELECT DISTINCT print_job_id FROM print_job_spools")
            ).scalars()

            assert set(attempts) == {1}


class TestConstraints:
    @pytest.mark.parametrize(
        "values",
        [
            pytest.param(
                {"role": "reported", "spool_id": 5}, id="report-without-provider"
            ),
            pytest.param(
                {
                    "role": "reported",
                    "provider": "spoolman",
                    "tool_index": 0,
                    "spool_id": 5,
                },
                id="report-with-tool",
            ),
            pytest.param(
                {"role": "planned", "provider": "spoolman", "spool_id": 5},
                id="plan-with-provider",
            ),
            pytest.param({"role": "planned", "spool_id": 0}, id="non-positive-spool"),
            pytest.param(
                {"role": "planned", "tool_index": -1, "spool_id": 5}, id="negative-tool"
            ),
            pytest.param({"role": "consumed", "spool_id": 5}, id="unknown-role"),
        ],
    )
    def test_refuses_a_row_outside_the_split(self, upgraded, values) -> None:
        engine, _, _ = upgraded

        with pytest.raises(IntegrityError):
            _insert_spool(engine, **values)

    def test_refuses_a_second_spool_for_one_planned_tool(self, upgraded) -> None:
        engine, _, _ = upgraded
        _insert_spool(engine, role="planned", tool_index=0, spool_id=5, print_job_id=2)

        with pytest.raises(IntegrityError):
            _insert_spool(
                engine, role="planned", tool_index=0, spool_id=6, print_job_id=2
            )

    def test_refuses_a_spool_reported_twice_by_one_provider(self, upgraded) -> None:
        engine, _, _ = upgraded
        report = {"role": "reported", "provider": "spoolman", "spool_id": 5}
        _insert_spool(engine, **report)

        with pytest.raises(IntegrityError):
            _insert_spool(engine, **report)


class TestDowngrade:
    def test_drops_the_records_but_keeps_the_attempts_spool(self, upgraded) -> None:
        engine, config, _ = upgraded
        _insert_spool(engine, role="reported", provider="spoolman", spool_id=15)

        command.downgrade(config, PREVIOUS)

        with engine.connect() as connection:
            assert "print_job_spools" not in inspect(connection).get_table_names()
            legacy = connection.execute(
                text("SELECT id, spool_id, spool_name FROM print_jobs ORDER BY id")
            ).all()

        assert [tuple(row) for row in legacy] == [
            (1, 12, "PLA Red"),
            (2, None, None),
            (3, 0, "placeholder"),
        ]
