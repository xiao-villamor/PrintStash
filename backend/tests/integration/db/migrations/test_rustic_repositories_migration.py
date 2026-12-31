"""Snapshot repositories arrive beside the existing backups, and can leave again.

The upgrade rebuilds the tables that name every kind of work. A vault that already
ran Jobs keeps each of them, and a vault that goes back to the previous release holds
no work that release cannot read.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime

import pytest
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

REVISION = "e0f3b2430790"
PREVIOUS = "4f9503ec83d7"
KEPT = (
    "storage_connections",
    "jobs",
    "reconcile_cursors",
    "derivative_group_regenerations",
)
ADDED = {"rustic_repositories", "rustic_snapshots", "rustic_tasks"}
SNAPSHOT_WORK = ("backups.snapshot", "backups.snapshot_schedule")
type Rows = dict[str, list[dict[str, object]]]


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def populated(
    request: pytest.FixtureRequest, sqlite_at_revision: Callable[[str], str]
) -> Iterator[Engine]:
    """A vault of the previous release that already backed up and derived."""
    if request.param == "postgresql":
        url = fresh_postgres_database("rustic_repositories")
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        url = sqlite_at_revision(PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            "storage_connections",
            id=7,
            name="Offsite",
            kind="S3",
            purpose="backup",
            config_json='{"bucket":"copies"}',
        )
        _seed_work(connection, "backups.create")
    yield engine
    engine.dispose()


def _seed_job(connection, kind: str) -> None:
    seed_schema_row(
        connection,
        "jobs",
        id=kind,
        kind=kind,
        priority="interactive",
        state="completed",
        status_json="{}",
    )


def _seed_cursor(connection, kind: str) -> None:
    seed_schema_row(
        connection,
        "reconcile_cursors",
        source=kind,
        pass_priority=None,
        discovery_next_priority="interactive",
    )


def _seed_regeneration(connection, kind: str) -> None:
    seed_schema_row(
        connection, "derivative_group_regenerations", definition=kind, kind="previews"
    )


SEEDS = {
    "jobs": _seed_job,
    "reconcile_cursors": _seed_cursor,
    "derivative_group_regenerations": _seed_regeneration,
}


def _seed_work(connection, kind: str) -> None:
    for seed in SEEDS.values():
        seed(connection, kind)


def _seed_repository(connection, repository_id: str, **values: object) -> None:
    ready = {
        "id": repository_id,
        "target": repository_id,
        "state": "ready",
        "rustic_id": repository_id,
        "password_secret": "enc:v1:password",
        "time_utc": "02:00",
    }
    seed_schema_row(connection, "rustic_repositories", **ready | values)


def _seed_snapshots(engine: Engine) -> None:
    with engine.begin() as connection:
        _seed_repository(
            connection, "primary", connection_id=7, enabled=True, automatic=True
        )
        _seed_repository(connection, "replica", primary_id="primary")
        seed_schema_row(
            connection,
            "rustic_snapshots",
            repository_id="primary",
            snapshot_id="a" * 64,
            created_at=datetime(2026, 1, 1),
        )
        seed_schema_row(
            connection, "rustic_tasks", id="one", action="prune", state="completed"
        )
        for kind in SNAPSHOT_WORK:
            _seed_work(connection, kind)


def _rows(engine: Engine) -> Rows:
    with engine.connect() as connection:
        return {
            table: [
                dict(row)
                for row in connection.execute(text(f"SELECT * FROM {table}")).mappings()
            ]
            for table in KEPT
        }


def _upgrade(engine: Engine) -> None:
    command.upgrade(_alembic_config(_url(engine)), REVISION)


def _downgrade(engine: Engine) -> None:
    command.downgrade(_alembic_config(_url(engine)), PREVIOUS)


def _url(engine: Engine) -> str:
    return engine.url.render_as_string(hide_password=False)


class TestUpgrade:
    def test_keeps_the_existing_rows(self, populated: Engine) -> None:
        before = _rows(populated)
        assert all(len(rows) == 1 for rows in before.values())

        _upgrade(populated)

        assert _rows(populated) == before

    def test_stores_snapshots_with_their_work(self, populated: Engine) -> None:
        _upgrade(populated)

        _seed_snapshots(populated)

        assert {row["kind"] for row in _rows(populated)["jobs"]} == {
            "backups.create",
            *SNAPSHOT_WORK,
        }

    @pytest.mark.parametrize(
        "values",
        [
            pytest.param({"rustic_id": None}, id="ready-without-identity"),
            pytest.param({"password_secret": None}, id="ready-without-password"),
            pytest.param({"automatic": True}, id="automatic-while-off"),
            pytest.param(
                {"automatic": True, "enabled": True, "primary_id": "first"},
                id="automatic-replica",
            ),
            pytest.param({"state": "lost"}, id="unknown-state"),
            pytest.param({"target": "first"}, id="same-target"),
            pytest.param({"rustic_id": "first"}, id="same-repository"),
        ],
    )
    def test_refuses_an_impossible_repository(
        self, populated: Engine, values: dict[str, object]
    ) -> None:
        _upgrade(populated)
        with populated.begin() as connection:
            _seed_repository(connection, "first")

        with pytest.raises(IntegrityError), populated.begin() as connection:
            _seed_repository(connection, "second", **values)


class TestDowngrade:
    def test_forgets_only_the_snapshots(self, populated: Engine) -> None:
        before = _rows(populated)
        _upgrade(populated)
        _seed_snapshots(populated)

        _downgrade(populated)

        assert _rows(populated) == before
        assert not ADDED & set(inspect(populated).get_table_names())

    @pytest.mark.parametrize("kind", SNAPSHOT_WORK)
    @pytest.mark.parametrize("table", SEEDS)
    def test_refuses_snapshot_work_again(
        self, populated: Engine, table: str, kind: str
    ) -> None:
        _upgrade(populated)
        _downgrade(populated)

        with pytest.raises(IntegrityError), populated.begin() as connection:
            SEEDS[table](connection, kind)

    def test_can_be_upgraded_again(self, populated: Engine) -> None:
        before = _rows(populated)
        _upgrade(populated)
        _seed_snapshots(populated)
        _downgrade(populated)

        _upgrade(populated)

        assert _rows(populated) == before
        with populated.connect() as connection:
            for table in sorted(ADDED):
                assert connection.scalar(text(f"SELECT count(*) FROM {table}")) == 0, (
                    table
                )
        _seed_snapshots(populated)
