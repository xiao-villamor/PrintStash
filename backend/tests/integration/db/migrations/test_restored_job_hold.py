"""Installing the restore hold changes no job; removing it releases none."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.db.migrate import _alembic_config
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "b261c83808ab"
REVISION = "bd6b67c2d0fa"


def _seed(connection: Connection, holds: dict[int, str | None]) -> None:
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
    for job_id, hold in holds.items():
        seed_schema_row(
            connection,
            "print_jobs",
            id=job_id,
            file_id=1,
            model_id=1,
            state="QUEUED",
            hold_reason=hold,
        )


def _holds(connection: Connection) -> dict[int, str | None]:
    return {
        job_id: hold
        for job_id, hold in connection.execute(
            text("SELECT id, hold_reason FROM print_jobs")
        )
    }


def _shape(connection: Connection) -> dict[str, str]:
    """The exact SQL of every trigger, and of every index on the rebuilt table."""
    return {
        name: sql
        for name, sql in connection.execute(
            text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' "
                "OR (type = 'index' AND tbl_name = 'print_jobs' AND sql IS NOT NULL)"
            )
        )
    }


class TestRestoredJobHoldMigration:
    def test_changes_no_existing_job(
        self, sqlite_at_revision: Callable[[str], str]
    ) -> None:
        url = sqlite_at_revision(PREVIOUS)
        engine = create_engine(url)
        holds = {1: None, 2: "feed_slot_empty"}
        with engine.begin() as connection:
            _seed(connection, holds)
            before = _shape(connection)

        command.upgrade(_alembic_config(url), REVISION)

        with engine.begin() as connection:
            assert _holds(connection) == holds
            assert _shape(connection) == before
            connection.execute(
                text("UPDATE print_jobs SET hold_reason = 'restored_from_backup'")
            )
            with pytest.raises(IntegrityError):
                connection.execute(
                    text("UPDATE print_jobs SET hold_reason = 'no_such_reason'")
                )
        with engine.begin() as connection, pytest.raises(IntegrityError):
            connection.execute(
                text(
                    "UPDATE print_jobs "
                    "SET hold_reason_before_restore = 'restored_from_backup'"
                )
            )
        engine.dispose()

    def test_downgrade_leaves_a_restored_job_held(
        self, sqlite_at_revision: Callable[[str], str]
    ) -> None:
        url = sqlite_at_revision(REVISION)
        engine = create_engine(url)
        with engine.begin() as connection:
            _seed(connection, {1: "restored_from_backup", 2: None})
            before = _shape(connection)

        command.downgrade(_alembic_config(url), PREVIOUS)

        with engine.begin() as connection:
            assert _holds(connection) == {1: "feed_state_unknown", 2: None}
            assert _shape(connection) == before
        engine.dispose()
