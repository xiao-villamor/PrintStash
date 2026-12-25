"""Reusing an Alembic prefix must leave each SQLite upgrade independent."""

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from alembic import command
from app.db.migrate import _alembic_config, schema_is_current
from tests.integration.db.migrations.conftest import UPGRADE, SqlitePrefixes

BEFORE = "a1c7e4f9b23d"
AFTER = "b2d8f6a1c94e"


def _revision(url: str) -> str:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return connection.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
    finally:
        engine.dispose()


def _dump(path: Path) -> list[list[str]]:
    """Every statement with its lines sorted: a table rebuild orders constraints freely."""
    connection = sqlite3.connect(path)
    try:
        return sorted(
            sorted(line.rstrip(", ") for line in statement.splitlines())
            for statement in connection.iterdump()
        )
    finally:
        connection.close()


class TestMigrationSnapshots:
    def test_upgrading_one_copy_leaves_the_next_at_its_parent(self, sqlite_at_revision):
        first = sqlite_at_revision(BEFORE)
        command.upgrade(_alembic_config(first), AFTER)

        second = sqlite_at_revision(BEFORE)

        assert _revision(first) == AFTER
        assert _revision(second) == BEFORE

    def test_each_revision_has_its_own_snapshot(self, sqlite_at_revision):
        assert _revision(sqlite_at_revision(BEFORE)) == BEFORE
        assert _revision(sqlite_at_revision(AFTER)) == AFTER

    def test_the_head_copy_carries_every_migration(self, sqlite_at_head):
        assert schema_is_current(sqlite_at_head)


class TestSharedPrefix:
    @pytest.fixture
    def prefixes(self, tmp_path: Path) -> SqlitePrefixes:
        return SqlitePrefixes(tmp_path / "prefixes")

    def test_a_stretch_by_stretch_prefix_equals_one_whole_run(
        self, prefixes: SqlitePrefixes, tmp_path: Path
    ):
        whole = tmp_path / "whole.sqlite"
        UPGRADE(_alembic_config(f"sqlite:///{whole}"), AFTER)

        prefixes.path(BEFORE)

        assert _dump(prefixes.path(AFTER)) == _dump(whole)

    def test_places_the_prefix_under_a_new_database(
        self, prefixes: SqlitePrefixes, tmp_path: Path
    ):
        new = tmp_path / "vault.sqlite"

        prefixes.start(_alembic_config(f"sqlite:///{new}"), BEFORE)

        assert _revision(f"sqlite:///{new}") == BEFORE

    @pytest.mark.parametrize("revision", ["head", "+1", "missing"])
    def test_only_an_explicit_revision_starts_from_a_prefix(
        self, prefixes: SqlitePrefixes, tmp_path: Path, revision: str
    ):
        new = tmp_path / "vault.sqlite"

        prefixes.start(_alembic_config(f"sqlite:///{new}"), revision)

        assert not new.exists()

    def test_leaves_an_existing_database_alone(
        self, prefixes: SqlitePrefixes, tmp_path: Path
    ):
        existing = tmp_path / "vault.sqlite"
        with sqlite3.connect(existing) as connection:
            connection.execute("CREATE TABLE operator_notes (body TEXT)")
        connection.close()
        before = existing.read_bytes()

        prefixes.start(_alembic_config(f"sqlite:///{existing}"), BEFORE)

        assert existing.read_bytes() == before
