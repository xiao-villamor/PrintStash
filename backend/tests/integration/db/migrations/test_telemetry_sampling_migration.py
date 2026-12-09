"""Storing the telemetry sampling choice keeps the configuration's triggers.

Adding the two ``system_config`` columns rebuilds the table on SQLite, which
drops every trigger on it, including the one that advances
``vault_edit_version`` on each change. A lost trigger lets two editors
overwrite each other's settings without a conflict.
"""

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database

PREVIOUS = "81ce51ddd9a4"
REVISION = "169edc9229fb"


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def previous_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    url = (
        fresh_postgres_database("telemetry_sampling_upgrade")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'telemetry-sampling.sqlite'}"
    )
    if request.param == "postgresql":
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        command.upgrade(_alembic_config(url), PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as connection:
            connection.execute(
                text("""
                INSERT INTO system_config (
                    id, currency, oidc_client_id, backup_retention_days,
                    auto_mark_known_good, external_libraries_enabled,
                    notifications_enabled, spoolman_enabled,
                    spoolman_write_enabled, spoolman_write_force, created_at, updated_at
                ) VALUES (
                    1, 'EUR', 'kept-client', 17,
                    true, false, false, false, false, false,
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
            """)
            )
    finally:
        engine.dispose()
    return url


def _edit_advances_the_version(url: str) -> bool:
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as connection:
            before = connection.execute(
                text("SELECT vault_edit_version FROM system_config WHERE id=1")
            ).scalar_one()
            connection.execute(
                text("UPDATE system_config SET currency='GBP' WHERE id=1")
            )
            after = connection.execute(
                text("SELECT vault_edit_version FROM system_config WHERE id=1")
            ).scalar_one()
        return after == before + 1
    finally:
        engine.dispose()


class TestTelemetrySamplingMigration:
    def test_upgrade_keeps_the_edit_version_trigger(self, previous_url: str) -> None:
        command.upgrade(_alembic_config(previous_url), REVISION)

        assert _edit_advances_the_version(previous_url)

    def test_upgrade_carries_existing_configuration_with_no_sampling_choice(
        self, previous_url: str
    ) -> None:
        command.upgrade(_alembic_config(previous_url), REVISION)
        engine = create_engine(normalize_database_url(previous_url))
        try:
            with engine.begin() as connection:
                row = connection.execute(
                    text(
                        "SELECT oidc_client_id, backup_retention_days, "
                        "analytics_telemetry_enabled, analytics_telemetry_interval "
                        "FROM system_config WHERE id=1"
                    )
                ).one()
        finally:
            engine.dispose()

        assert tuple(row) == ("kept-client", 17, None, None)

    def test_downgrade_keeps_the_edit_version_trigger(self, previous_url: str) -> None:
        config = _alembic_config(previous_url)
        command.upgrade(config, REVISION)
        command.downgrade(config, PREVIOUS)

        assert _edit_advances_the_version(previous_url)
