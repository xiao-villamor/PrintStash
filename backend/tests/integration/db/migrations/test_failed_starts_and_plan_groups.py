"""Failed starts and group plans arrive beside old jobs and plans, which stay as they were."""

from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "06b1c664f45a"
REVISION = "933f47821348"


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
        fresh_postgres_database("failed_starts")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'failed-starts.sqlite'}"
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
        seed_schema_row(
            connection,
            "print_jobs",
            id=1,
            file_id=1,
            model_id=1,
            state="FAILED",
            error="provider_error",
            printer_file_size=9347,
        )
        seed_schema_row(
            connection,
            "multipart_builds",
            id=1,
            composition_name="Table",
            name="Kitchen table",
            object_quantity=1,
        )
        for part in (1, 2):
            seed_schema_row(
                connection,
                "multipart_build_parts",
                id=part,
                build_id=1,
                name=f"Leg {part}",
                quantity=6,
                required_units=6,
                choices_json="[]",
                revision_id=1,
            )
        seed_schema_row(
            connection,
            "multipart_build_part_plans",
            part_id=1,
            units_per_job=4,
            job_count=2,
            remaining_units=6,
            revision_id=1,
            routing_strategy="least_busy",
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


_JOBS = "SELECT id, state, error, printer_file_size FROM print_jobs"
_PLANS = "SELECT part_id, units_per_job, job_count, routing_strategy FROM multipart_build_part_plans"
_FAILURES = "SELECT job_id, error FROM print_dispatch_failures"
_FAIL = (
    "INSERT INTO print_dispatch_failures (job_id, error, failed_at)"
    " VALUES (1, 'provider_error', '2026-01-01 00:00:00')"
)
_OLD_JOBS = [(1, "FAILED", "provider_error", 9347)]
_OLD_PLANS = [(1, 4, 2, "least_busy")]


class TestUpgrade:
    def test_keeps_an_old_job_without_inventing_attempts(self, vault: Vault) -> None:
        command.upgrade(_alembic_config(vault.url), REVISION)

        assert _rows(vault.engine, _JOBS) == _OLD_JOBS
        assert _rows(vault.engine, _FAILURES) == []

    def test_keeps_an_old_plan_without_a_group(self, vault: Vault) -> None:
        command.upgrade(_alembic_config(vault.url), REVISION)

        assert _rows(vault.engine, _PLANS) == _OLD_PLANS
        assert _rows(
            vault.engine, "SELECT target_group FROM multipart_build_part_plans"
        ) == [(None,)]

    def test_a_plan_routed_by_load_takes_a_group(self, vault: Vault) -> None:
        command.upgrade(_alembic_config(vault.url), REVISION)

        _write(
            vault.engine, "UPDATE multipart_build_part_plans SET target_group = 'F31-B'"
        )

        assert _rows(
            vault.engine, "SELECT target_group FROM multipart_build_part_plans"
        ) == [("F31-B",)]

    @pytest.mark.parametrize(
        ("strategy", "group"),
        [
            pytest.param("manual", "F31-B", id="a-manual-plan-with-a-group"),
            pytest.param("least_busy", "", id="an-empty-group"),
            pytest.param("least_busy", "  ", id="a-blank-group"),
        ],
    )
    def test_refuses_an_impossible_group(
        self, vault: Vault, strategy: str, group: str
    ) -> None:
        command.upgrade(_alembic_config(vault.url), REVISION)

        with pytest.raises(IntegrityError):
            _write(
                vault.engine,
                "UPDATE multipart_build_part_plans"
                f" SET routing_strategy = '{strategy}', target_group = '{group}'",
            )


class TestDowngrade:
    def test_removes_only_what_the_upgrade_added(self, vault: Vault) -> None:
        config = _alembic_config(vault.url)
        command.upgrade(config, REVISION)
        _write(vault.engine, _FAIL)
        _write(
            vault.engine, "UPDATE multipart_build_part_plans SET target_group = 'F31-B'"
        )

        command.downgrade(config, PREVIOUS)

        assert "print_dispatch_failures" not in inspect(vault.engine).get_table_names()
        assert _rows(vault.engine, _JOBS) == _OLD_JOBS
        assert _rows(vault.engine, _PLANS) == _OLD_PLANS

    def test_a_second_upgrade_starts_clean(self, vault: Vault) -> None:
        config = _alembic_config(vault.url)
        command.upgrade(config, REVISION)
        _write(vault.engine, _FAIL)
        command.downgrade(config, PREVIOUS)

        command.upgrade(config, REVISION)

        assert _rows(vault.engine, _FAILURES) == []
