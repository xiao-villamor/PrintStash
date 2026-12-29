"""Adding a start time schedules no job; removing it starts none early."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.db.migrate import _alembic_config
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "39a518949a92"
REVISION = "af7786d70197"
START = datetime(2026, 12, 29, 2)
LATEST = datetime(2026, 12, 29, 8)


def _seed(connection: Connection, jobs: dict[int, dict[str, object]]) -> None:
    seed_schema_row(connection, "models", id=1, name="Cube", slug="cube", hash="cube")
    seed_schema_row(
        connection,
        "files",
        id=1,
        model_id=1,
        path="cube.gcode",
        original_filename="cube.gcode",
        file_type="GCODE",
        version=1,
        sha256="0" * 64,
    )
    for job_id, values in jobs.items():
        seed_schema_row(
            connection,
            "print_jobs",
            **{"id": job_id, "file_id": 1, "model_id": 1, "state": "QUEUED"} | values,
        )


def _triggers(connection: Connection) -> dict[str, str]:
    """Those of the tables that exist on both sides of the revision."""
    rows = connection.execute(
        text(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' "
            "AND tbl_name != 'print_reviews'"
        )
    )
    return {name: sql for name, sql in rows}


def _holds(connection: Connection) -> dict[int, str | None]:
    rows = connection.execute(text("SELECT id, hold_reason FROM print_jobs"))
    return {job_id: hold for job_id, hold in rows}


class TestScheduledStartMigration:
    def test_leaves_every_existing_job_without_a_start(
        self, sqlite_at_revision: Callable[[str], str]
    ) -> None:
        url = sqlite_at_revision(PREVIOUS)
        engine = create_engine(url)
        with engine.begin() as connection:
            _seed(connection, {1: {}, 2: {"hold_reason": "feed_slot_empty"}})
            before = _triggers(connection)

        command.upgrade(_alembic_config(url), REVISION)

        with engine.begin() as connection:
            assert _triggers(connection) == before
            assert _holds(connection) == {1: None, 2: "feed_slot_empty"}
            starts = connection.execute(
                text(
                    "SELECT start_mode, scheduled_start_at, latest_start_at "
                    "FROM print_jobs"
                )
            ).all()
            assert starts == [(None, None, None)] * 2
        engine.dispose()

    @pytest.mark.parametrize(
        "assignment",
        [
            pytest.param("start_mode = 'at_time'", id="a-mode-without-a-time"),
            pytest.param(f"scheduled_start_at = '{START}'", id="a-time-without-a-mode"),
            pytest.param(
                f"start_mode = 'cheapest', scheduled_start_at = '{START}'",
                id="cheapest-without-a-latest-start",
            ),
            pytest.param(
                f"start_mode = 'cheapest', scheduled_start_at = '{LATEST}', "
                f"latest_start_at = '{START}'",
                id="a-start-after-the-latest-one",
            ),
        ],
    )
    def test_refuses_an_impossible_start(
        self, sqlite_at_revision: Callable[[str], str], assignment: str
    ) -> None:
        engine = create_engine(sqlite_at_revision(REVISION))
        with engine.begin() as connection:
            _seed(connection, {1: {}})
        with engine.begin() as connection, pytest.raises(IntegrityError):
            connection.execute(text(f"UPDATE print_jobs SET {assignment}"))
        engine.dispose()

    def test_downgrade_holds_a_job_that_waits_for_its_time(
        self, sqlite_at_revision: Callable[[str], str]
    ) -> None:
        url = sqlite_at_revision(REVISION)
        engine = create_engine(url)
        waiting = {"start_mode": "at_time", "scheduled_start_at": START}
        missed = {
            "start_mode": "cheapest",
            "scheduled_start_at": START,
            "latest_start_at": LATEST,
            "hold_reason": "start_window_missed",
        }
        with engine.begin() as connection:
            _seed(
                connection,
                {1: waiting, 2: missed, 3: {}, 4: waiting | {"state": "COMPLETED"}},
            )
            before = _triggers(connection)

        command.downgrade(_alembic_config(url), PREVIOUS)

        with engine.begin() as connection:
            assert _holds(connection) == {
                1: "feed_state_unknown",
                2: "feed_state_unknown",
                3: None,
                4: None,
            }
            assert _triggers(connection) == before
        engine.dispose()
