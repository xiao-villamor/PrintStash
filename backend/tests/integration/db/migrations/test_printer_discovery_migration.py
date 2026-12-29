"""Allowing the discovery Job rebuilds the Job table and must keep what is queued."""

from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database

PREVIOUS = "39a518949a92"
REVISION = "af7786d70197"
TABLES = {
    "discovered_printers",
    "slicer_print_requests",
    "printer_discovery_detectors",
    "printer_discovery_ranges",
    "printer_discovery_settings",
}


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def previous_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "postgresql":
        url = fresh_postgres_database("printer_discovery_upgrade")
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        url = f"sqlite:///{tmp_path / 'printer-discovery.sqlite'}"
        command.upgrade(_alembic_config(url), PREVIOUS)
    return url


@pytest.fixture
def engine(previous_url: str):
    engine = create_engine(normalize_database_url(previous_url))
    with engine.begin() as connection:
        _queue(connection, "waiting", "printing.history_sync")
    yield engine
    engine.dispose()


def _queue(connection, job_id: str, kind: str) -> None:
    connection.execute(
        text(
            "INSERT INTO jobs (id, kind, state, status_json, attempts, created_at,"
            " updated_at, subject_key, priority, resubmits, execution_epoch)"
            " VALUES (:id, :kind, 'queued', '{}', 0, CURRENT_TIMESTAMP,"
            " CURRENT_TIMESTAMP, 'subject', 'backfill', 0, 'epoch')"
        ),
        {"id": job_id, "kind": kind},
    )


def _triggers(engine: Engine) -> set[str]:
    catalogue = (
        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        if engine.dialect.name == "sqlite"
        else "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"
    )
    with engine.connect() as connection:
        return set(connection.execute(text(catalogue)).scalars())


class TestUpgrade:
    def test_keeps_a_queued_job(self, previous_url: str, engine: Engine) -> None:
        command.upgrade(_alembic_config(previous_url), REVISION)

        with engine.connect() as connection:
            rows = connection.execute(text("SELECT id, kind, state FROM jobs")).all()
        assert [tuple(row) for row in rows] == [
            ("waiting", "printing.history_sync", "queued")
        ]

    def test_accepts_the_discovery_job(self, previous_url: str, engine: Engine) -> None:
        command.upgrade(_alembic_config(previous_url), REVISION)

        with engine.begin() as connection:
            _queue(connection, "search", "printing.discover")
            count = connection.execute(text("SELECT count(*) FROM jobs")).scalar_one()
        assert count == 2

    def test_keeps_every_trigger(self, previous_url: str, engine: Engine) -> None:
        before = _triggers(engine)

        command.upgrade(_alembic_config(previous_url), REVISION)

        assert _triggers(engine) >= before


class TestDowngrade:
    def test_removes_only_the_new_tables(
        self, previous_url: str, engine: Engine
    ) -> None:
        before = set(inspect(engine).get_table_names())
        command.upgrade(_alembic_config(previous_url), REVISION)
        assert set(inspect(engine).get_table_names()) >= before | TABLES

        command.downgrade(_alembic_config(previous_url), PREVIOUS)

        assert set(inspect(engine).get_table_names()) == before

    def test_removes_only_the_jobs_the_previous_release_cannot_read(
        self, previous_url: str, engine: Engine
    ) -> None:
        command.upgrade(_alembic_config(previous_url), REVISION)
        with engine.begin() as connection:
            _queue(connection, "search", "printing.discover")

        command.downgrade(_alembic_config(previous_url), PREVIOUS)

        with engine.connect() as connection:
            jobs = connection.execute(text("SELECT id FROM jobs")).scalars().all()
        assert jobs == ["waiting"]

    def test_refuses_the_new_job_kind_again(
        self, previous_url: str, engine: Engine
    ) -> None:
        command.upgrade(_alembic_config(previous_url), REVISION)

        command.downgrade(_alembic_config(previous_url), PREVIOUS)

        with pytest.raises(IntegrityError), engine.begin() as connection:
            _queue(connection, "search", "printing.discover")
