"""Upgrading adds an unused local inventory and keeps the Spoolman connection.

The upgrade rebuilds ``system_config`` on SQLite, which drops its triggers. If
one is not put back, a stale settings form silently overwrites a newer one. The
database itself refuses a local inventory beside a Spoolman connection.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "6bdae09f919d"
REVISION = "d89824cd0e7a"

_VERSIONS = text(
    "SELECT vault_edit_version, notification_edit_version, search_edit_version, "
    "spoolman_edit_version, spoolman_target_version FROM system_config WHERE id = 1"
)


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def upgraded(request, sqlite_at_revision):
    url = (
        sqlite_at_revision(PREVIOUS)
        if request.param == "sqlite"
        else fresh_postgres_database("local_spools")
    )
    config = _alembic_config(url)
    if request.param == "postgresql":
        run_migrations(url)
        command.downgrade(config, PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            "system_config",
            id=1,
            currency="EUR",
            spoolman_base_url="http://spoolman.local:7912",
            spoolman_enabled=False,
            spoolman_write_enabled=True,
        )
    command.upgrade(config, REVISION)
    try:
        yield engine, config
    finally:
        engine.dispose()


def _execute(engine: Engine, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement))


def _edit_every_contract(engine: Engine) -> tuple[int, ...]:
    """Change one field of each settings form and return how far each advanced."""
    with engine.begin() as connection:
        before = connection.execute(_VERSIONS).one()
        connection.execute(
            text(
                "UPDATE system_config SET currency = 'USD', "
                "notifications_enabled = NOT notifications_enabled, "
                "ai_search_settings_json = '{}', "
                "spoolman_base_url = 'http://other.local:7912' WHERE id = 1"
            )
        )
        after = connection.execute(_VERSIONS).one()
    return tuple(new - old for new, old in zip(after, before, strict=True))


class TestUpgrade:
    def test_keeps_a_switched_off_spoolman_connection(self, upgraded) -> None:
        engine, _ = upgraded

        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT currency, spoolman_base_url, spoolman_enabled, "
                    "spoolman_write_enabled, local_inventory_enabled "
                    "FROM system_config"
                )
            ).one()

        assert tuple(row) == ("EUR", "http://spoolman.local:7912", 0, 1, 0)

    def test_keeps_every_settings_form_versioned(self, upgraded) -> None:
        engine, _ = upgraded

        assert _edit_every_contract(engine) == (1, 1, 1, 1, 1)


class TestConstraints:
    def test_refuses_a_local_inventory_beside_spoolman(self, upgraded) -> None:
        engine, _ = upgraded

        with pytest.raises(IntegrityError):
            _execute(engine, "UPDATE system_config SET local_inventory_enabled = true")

    @pytest.mark.parametrize(
        ("kind", "delta", "balance"),
        [
            pytest.param("opening", 5, 5, id="second-opening"),
            pytest.param("net", -6, -1, id="negative-balance"),
            pytest.param("printed", -1, 4, id="unknown-kind"),
        ],
    )
    def test_refuses_an_impossible_movement(
        self, upgraded, kind: str, delta: int, balance: int
    ) -> None:
        engine, _ = upgraded
        movement = {"spool_id": 1, "reason": "Seed", "request_digest": "a" * 64}
        with engine.begin() as connection:
            seed_schema_row(
                connection,
                "local_spools",
                id=1,
                revision=1,
                name="Roll",
                material="PLA",
                initial_mg=5,
                remaining_mg=5,
            )
            seed_schema_row(
                connection,
                "local_spool_movements",
                kind="opening",
                delta_mg=5,
                balance_mg=5,
                operation_id="first",
                **movement,
            )

        with pytest.raises(IntegrityError), engine.begin() as connection:
            seed_schema_row(
                connection,
                "local_spool_movements",
                kind=kind,
                delta_mg=delta,
                balance_mg=balance,
                operation_id="second",
                **movement,
            )


class TestDowngrade:
    def test_removes_only_the_local_inventory(self, upgraded) -> None:
        engine, config = upgraded

        command.downgrade(config, PREVIOUS)

        with engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
            address = connection.execute(
                text("SELECT spoolman_base_url FROM system_config")
            ).scalar_one()
        assert not tables & {"local_spools", "local_spool_movements"}
        assert address == "http://spoolman.local:7912"

    def test_keeps_every_settings_form_versioned(self, upgraded) -> None:
        engine, config = upgraded

        command.downgrade(config, PREVIOUS)

        assert _edit_every_contract(engine) == (1, 1, 1, 1, 1)
