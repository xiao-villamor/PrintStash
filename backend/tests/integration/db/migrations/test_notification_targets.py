"""Channel targets become checked text without losing a channel or its history."""

from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "39a518949a92"
REVISION = "af7786d70197"


class Vault(NamedTuple):
    engine: Engine
    url: str


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def vault(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Vault]:
    url = (
        fresh_postgres_database("notification_targets")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'notification-targets.sqlite'}"
    )
    run_migrations(url)
    command.downgrade(_alembic_config(url), PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        yield Vault(engine, url)
    finally:
        engine.dispose()


def _channel(engine: Engine, target: str, *, failure: str | None = None) -> None:
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            "notification_channels",
            name=target.lower(),
            target=target,
            config_json="{}",
            events_json="[]",
            last_failure=failure,
        )
        channel = connection.execute(
            text("SELECT id FROM notification_channels WHERE name = :name"),
            {"name": target.lower()},
        ).scalar_one()
        seed_schema_row(
            connection,
            "notification_deliveries",
            channel_id=channel,
            event_type="print_completed",
            status="FAILED",
            context_json="{}",
            last_failure=failure,
        )


def _rows(engine: Engine, statement: str) -> list[tuple]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(statement))]


_CHANNELS = "SELECT name, target, last_failure FROM notification_channels ORDER BY id"
_HISTORY = (
    "SELECT c.name, d.last_failure FROM notification_deliveries d "
    "JOIN notification_channels c ON c.id = d.channel_id ORDER BY d.id"
)


class TestNotificationTargets:
    def test_upgrade_keeps_every_channel_with_its_history(self, vault: Vault) -> None:
        for target in ("WEBHOOK", "DISCORD", "TELEGRAM", "NTFY"):
            _channel(vault.engine, target, failure="http")

        command.upgrade(_alembic_config(vault.url), REVISION)

        names = ["webhook", "discord", "telegram", "ntfy"]
        assert _rows(vault.engine, _CHANNELS) == [(n, n, "http") for n in names]
        assert _rows(vault.engine, _HISTORY) == [(n, "http") for n in names]

    def test_upgrade_keeps_the_trigger_that_versions_channel_edits(
        self, vault: Vault
    ) -> None:
        _channel(vault.engine, "WEBHOOK")
        command.upgrade(_alembic_config(vault.url), REVISION)
        version = "SELECT edit_version FROM notification_channels"
        [(before,)] = _rows(vault.engine, version)

        with vault.engine.begin() as connection:
            connection.execute(text("UPDATE notification_channels SET name = 'new'"))

        assert _rows(vault.engine, version) == [(before + 1,)]

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE notification_channels SET target = 'WEBHOOK'",
            "UPDATE notification_channels SET target = 'wechat'",
            "UPDATE notification_channels SET last_failure = 'boom'",
            "UPDATE notification_deliveries SET last_failure = 'boom'",
        ],
    )
    def test_upgrade_refuses_a_value_outside_the_closed_set(
        self, vault: Vault, statement: str
    ) -> None:
        _channel(vault.engine, "WEBHOOK")
        command.upgrade(_alembic_config(vault.url), REVISION)

        with pytest.raises(IntegrityError), vault.engine.begin() as connection:
            connection.execute(text(statement))

    def test_downgrade_keeps_what_the_previous_release_can_send(
        self, vault: Vault
    ) -> None:
        config = _alembic_config(vault.url)
        command.upgrade(config, REVISION)
        for target in ("telegram", "bark", "wecom", "feishu", "dingtalk"):
            _channel(vault.engine, target, failure="refused")

        command.downgrade(config, PREVIOUS)

        assert _rows(vault.engine, _CHANNELS) == [("telegram", "TELEGRAM", "transport")]
        assert _rows(vault.engine, _HISTORY) == [("telegram", "transport")]
        with pytest.raises(IntegrityError), vault.engine.begin() as connection:
            connection.execute(
                text("UPDATE notification_channels SET last_failure = 'refused'")
            )
