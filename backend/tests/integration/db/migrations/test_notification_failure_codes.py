"""Upgrading stores notification failures as codes, never the receiver's text."""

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

PREVIOUS = "71d58707672e"
REVISION = "f11edbbc54ed"


class Legacy(NamedTuple):
    engine: Engine
    url: str


_CHANNELS = {
    # name: (events_json, last_error)
    "rejected": (None, 'HTTP 401: {"error": "bad token hunter2"}'),
    "blocked": ('["print_failed"]', "blocked: 10.0.0.5 is not a public host"),
    "paused": ("[]", "auto-disabled after 10 consecutive failures: reset by peer"),
}
_DELIVERIES = {
    # last_error: context_json
    "cancelled": None,
    "insight_subscription_withdrawn": '{"printer": "Voron"}',
    "HTTP 503: try later": "{}",
    "connection reset by peer, token=hunter2": "{}",
}


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def legacy(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Legacy]:
    url = (
        fresh_postgres_database("notification_failures")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'notification-failures.sqlite'}"
    )
    if request.param == "postgresql":
        # The historical baseline creates the files/models FK cycle in an
        # order PostgreSQL rejects: install fresh, then step back one revision.
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        command.upgrade(_alembic_config(url), PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        for name, (events, error) in _CHANNELS.items():
            seed_schema_row(
                connection,
                "notification_channels",
                name=name,
                target="WEBHOOK",
                config_json="{}",
                events_json=events,
                last_error=error,
            )
        channel = connection.execute(
            text("SELECT id FROM notification_channels WHERE name = 'rejected'")
        ).scalar_one()
        for error, context in _DELIVERIES.items():
            seed_schema_row(
                connection,
                "notification_deliveries",
                channel_id=channel,
                event_type="print_completed",
                status="FAILED",
                context_json=context,
                last_error=error,
            )
    try:
        yield Legacy(engine, url)
    finally:
        engine.dispose()


def _channels(engine: Engine) -> dict[str, tuple]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT name, events_json, last_failure, last_failure_http_status "
                "FROM notification_channels"
            )
        ).all()
    return {name: tuple(rest) for name, *rest in rows}


def _deliveries(engine: Engine) -> list[tuple]:
    with engine.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT context_json, last_failure, last_failure_http_status "
                    "FROM notification_deliveries ORDER BY id"
                )
            )
        ]


class TestNotificationFailureCodes:
    def test_upgrade_replaces_receiver_text_with_closed_codes(
        self, legacy: Legacy
    ) -> None:
        engine = legacy.engine
        command.upgrade(_alembic_config(legacy.url), REVISION)

        assert _channels(engine) == {
            "rejected": ("[]", "http", 401),
            "blocked": ('["print_failed"]', "blocked_host", None),
            "paused": ("[]", None, None),
        }
        assert _deliveries(engine) == [
            ("{}", "cancelled", None),
            ('{"printer": "Voron"}', "insight_subscription_withdrawn", None),
            ("{}", "http", 503),
            ("{}", None, None),
        ]
        for table in ("notification_channels", "notification_deliveries"):
            columns = {c["name"] for c in inspect(engine).get_columns(table)}
            assert "last_error" not in columns

        # The columns are now required and limited to known failures.
        for statement in (
            "UPDATE notification_channels SET events_json = NULL",
            "UPDATE notification_deliveries SET context_json = NULL",
            "UPDATE notification_channels SET last_failure = 'HTTP 500: boom'",
            "UPDATE notification_deliveries SET last_failure = 'boom'",
        ):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(text(statement))

        # Rebuilding the table kept the trigger that versions channel edits.
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE notification_channels SET name = 'renamed' "
                    "WHERE name = 'blocked'"
                )
            )
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT edit_version FROM notification_channels "
                        "WHERE name = 'renamed'"
                    )
                ).scalar_one()
                == 2
            )

    def test_downgrade_restores_a_readable_error(self, legacy: Legacy) -> None:
        config = _alembic_config(legacy.url)
        command.upgrade(config, REVISION)
        command.downgrade(config, PREVIOUS)

        with legacy.engine.connect() as connection:
            channels = dict(
                connection.execute(
                    text("SELECT name, last_error FROM notification_channels")
                ).all()
            )
            deliveries = connection.execute(
                text("SELECT last_error FROM notification_deliveries ORDER BY id")
            ).scalars()
            assert channels == {
                "rejected": "HTTP 401",
                "blocked": "blocked_host",
                "paused": None,
            }
            assert list(deliveries) == [
                "cancelled",
                "insight_subscription_withdrawn",
                "HTTP 503",
                None,
            ]
