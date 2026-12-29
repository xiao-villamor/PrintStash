"""Recorded feeds survive the arrival of the Flashforge station, and its removal."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "1a62715d3821"
REVISION = "a9c242802b14"

_FEEDS = [
    ("spool-holder", "manual"),
    ("ams:0:1", "bambu_ams"),
    ("tool0", "moonraker_spoolman"),
    ("qidi_box:0:1", "qidi_box"),
    ("snapmaker_u1:0:1", "snapmaker_u1"),
    ("moonraker_lanes:0:0", "moonraker_lanes"),
]


def _add_slot(engine: Engine, slot_id: int, key: str, source: str) -> None:
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            "printer_material_slots",
            id=slot_id,
            printer_id=1,
            slot_key=key,
            label=key,
            state="LOADED",
            source=source,
        )


def _feeds(engine: Engine) -> list[tuple[str, str]]:
    with engine.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text("SELECT slot_key, source FROM printer_material_slots ORDER BY id")
            )
        ]


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def installed(
    request: pytest.FixtureRequest, sqlite_at_revision
) -> Iterator[tuple[Engine, str]]:
    if request.param == "postgresql":
        url = fresh_postgres_database("flashforge_station")
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        url = sqlite_at_revision(PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            "printers",
            id=1,
            name="Workshop",
            provider="flashforge",
            status="READY",
        )
    for slot_id, (key, source) in enumerate(_FEEDS, start=1):
        _add_slot(engine, slot_id, key, source)
    try:
        yield engine, url
    finally:
        engine.dispose()


class TestFlashforgeStationMigration:
    def test_upgrade_keeps_the_recorded_feeds(
        self, installed: tuple[Engine, str]
    ) -> None:
        engine, url = installed

        command.upgrade(_alembic_config(url), REVISION)

        assert _feeds(engine) == _FEEDS

    def test_upgrade_accepts_a_station_slot(
        self, installed: tuple[Engine, str]
    ) -> None:
        engine, url = installed
        command.upgrade(_alembic_config(url), REVISION)

        _add_slot(engine, 9, "flashforge_station:0:1", "flashforge_station")

        assert _feeds(engine)[-1] == ("flashforge_station:0:1", "flashforge_station")

    def test_upgrade_still_refuses_an_unknown_source(
        self, installed: tuple[Engine, str]
    ) -> None:
        engine, url = installed
        command.upgrade(_alembic_config(url), REVISION)

        with pytest.raises(IntegrityError):
            _add_slot(engine, 9, "mystery", "mystery_box")

    def test_downgrade_drops_only_the_station_slots(
        self, installed: tuple[Engine, str]
    ) -> None:
        engine, url = installed
        command.upgrade(_alembic_config(url), REVISION)
        _add_slot(engine, 9, "flashforge_station:0:1", "flashforge_station")

        command.downgrade(_alembic_config(url), PREVIOUS)

        assert _feeds(engine) == _FEEDS
