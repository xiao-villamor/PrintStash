"""Upgrade a vault with recorded prints to provider run identity and history syncs.

Existing attempts keep every recorded fact and gain empty run starts and energy:
the hub fills them for new runs, and nothing invents them for old ones. The
migration rebuilds ``print_jobs`` on SQLite, so it must keep the statistics
triggers other tables hold on it and the partial indexes the Printers summary
reads, each with its ``WHERE`` clause.
"""

from pathlib import Path

from sqlalchemy import Engine, text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config

PREVIOUS = "87426317c1a0"
REVISION = "81ce51ddd9a4"


def _engine(url: str) -> Engine:
    return create_engine(url)


def _triggers(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
            ).scalars()
        )


def _print_job_indexes(engine: Engine) -> set[tuple[str, str | None]]:
    """Each ``print_jobs`` index with its full definition."""
    with engine.connect() as connection:
        return {
            (name, sql)
            for name, sql in connection.execute(
                text(
                    "SELECT name, sql FROM sqlite_master"
                    " WHERE type = 'index' AND tbl_name = 'print_jobs'"
                )
            )
        }


def _recorded_vault(tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'history.sqlite'}"
    command.upgrade(_alembic_config(url), PREVIOUS)
    engine = _engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO models (id, name, slug, hash, created_at, updated_at)"
                    " VALUES (1, 'M', 'm', 'h', '2026-01-01', '2026-01-01')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO files (id, model_id, path, original_filename,"
                    " file_type, version, size_bytes, sha256, is_recommended,"
                    " is_external, uploaded_at)"
                    " VALUES (1, 1, '/f', 'f.gcode', 'gcode', 1, 1, 'sha',"
                    " 0, 0, '2026-01-01')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO print_jobs (id, file_id, model_id, remote_filename,"
                    " state, progress, source, provider_job_id, artifact_evidence, created_at,"
                    " updated_at)"
                    " VALUES (1, 1, 1, 'f.gcode', 'completed', 1.0, 'vault', '41', 'vault',"
                    " '2026-01-01', '2026-01-01')"
                )
            )
    finally:
        engine.dispose()
    return url


class TestProviderHistoryMigration:
    def test_upgrade_keeps_recorded_attempts(self, tmp_path: Path) -> None:
        url = _recorded_vault(tmp_path)

        command.upgrade(_alembic_config(url), REVISION)

        engine = _engine(url)
        try:
            with engine.connect() as connection:
                row = connection.execute(
                    text(
                        "SELECT state, provider_job_id, provider_started_at,"
                        " energy_kwh FROM print_jobs WHERE id = 1"
                    )
                ).one()
                syncs = connection.execute(
                    text("SELECT count(*) FROM printer_history_syncs")
                ).scalar_one()
        finally:
            engine.dispose()
        assert tuple(row) == ("completed", "41", None, None)
        assert syncs == 0

    def test_upgrade_keeps_every_print_job_index(self, tmp_path: Path) -> None:
        url = _recorded_vault(tmp_path)
        engine = _engine(url)
        before = _print_job_indexes(engine)
        engine.dispose()

        command.upgrade(_alembic_config(url), REVISION)

        engine = _engine(url)
        try:
            after = _print_job_indexes(engine)
        finally:
            engine.dispose()
        assert before <= after

    def test_downgrade_restores_the_previous_schema_intact(
        self, tmp_path: Path
    ) -> None:
        url = _recorded_vault(tmp_path)
        engine = _engine(url)
        before = _triggers(engine)
        indexes = _print_job_indexes(engine)
        engine.dispose()
        command.upgrade(_alembic_config(url), REVISION)

        command.downgrade(_alembic_config(url), PREVIOUS)

        engine = _engine(url)
        try:
            assert _triggers(engine) == before
            assert _print_job_indexes(engine) == indexes
            with engine.connect() as connection:
                state = connection.execute(
                    text("SELECT state FROM print_jobs WHERE id = 1")
                ).scalar_one()
                tables = set(
                    connection.execute(
                        text("SELECT name FROM sqlite_master WHERE type = 'table'")
                    ).scalars()
                )
        finally:
            engine.dispose()
        assert state == "completed"
        assert "printer_history_syncs" not in tables
