"""A vault stepped back from the newest release keeps what its owner wrote.

Each migration's own test starts from the revision before it, so the rows of those
tests never meet the downgrades of later releases. This one writes its rows at
``head`` and crosses all of them in one downgrade.
"""

import pytest
from sqlalchemy import create_engine, text
from sqlmodel import Session

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_external_library,
    build_file,
    build_model,
    build_notification_channel,
    build_system_config,
)

BEFORE_SETTINGS_EDIT_VERSIONS = "09232f601ed9"
SEARCH_SETTINGS = '{"enabled":true,"timezone":"Europe/Madrid"}'


class TestDowngradeFromHead:
    @pytest.mark.parametrize(
        "dialect",
        ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)],
    )
    def test_keeps_the_rows_written_at_head(self, dialect, tmp_path):
        url = (
            fresh_postgres_database("downgrade_from_head")
            if dialect == "postgresql"
            else f"sqlite:///{tmp_path / 'head.sqlite'}"
        )
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        try:
            with Session(engine) as session:
                build_system_config(
                    session,
                    currency="EUR",
                    notifications_enabled=True,
                    ai_search_settings_json=SEARCH_SETTINGS,
                )
                build_notification_channel(
                    session, name="Preserved channel", events=["print_completed"]
                )
                source = build_external_library(
                    session,
                    tmp_path / "source",
                    name="Preserved source",
                    scan_schedule="0 2 * * *",
                )
                source_id = source.id
                build_file(
                    session,
                    build_model(session),
                    external=True,
                    external_library_id=source_id,
                )

            command.downgrade(_alembic_config(url), BEFORE_SETTINGS_EDIT_VERSIONS)

            with engine.connect() as connection:
                assert connection.execute(
                    text(
                        "SELECT currency, notifications_enabled, ai_search_settings_json "
                        "FROM system_config"
                    )
                ).one() == ("EUR", True, SEARCH_SETTINGS)
                assert connection.execute(
                    text("SELECT name, events_json FROM notification_channels")
                ).one() == ("Preserved channel", '["print_completed"]')
                assert connection.execute(
                    text(
                        "SELECT id, name, root_path, scan_schedule FROM external_libraries"
                    )
                ).one() == (
                    source_id,
                    "Preserved source",
                    str(tmp_path / "source"),
                    "0 2 * * *",
                )
                assert connection.execute(
                    text("SELECT is_external, external_library_id FROM files")
                ).one() == (True, source_id)
        finally:
            engine.dispose()
