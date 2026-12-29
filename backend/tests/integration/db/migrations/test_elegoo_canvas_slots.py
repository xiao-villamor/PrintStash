"""Recorded slots survive the arrival of the Elegoo Canvas, and its removal."""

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

PREVIOUS = "39130261b4b6"
REVISION = "c6d67788ddd6"
TABLES = ["printer_material_slots", "printer_tools"]

_FEEDS = [
    "manual",
    "bambu_ams",
    "moonraker_spoolman",
    "qidi_box",
    "creality_cfs",
    "snapmaker_u1",
    "happy_hare",
    "moonraker_lanes",
    "flashforge_station",
]


def _add(engine: Engine, table: str, row_id: int, source: str) -> None:
    key = f"{source}:0:1"
    fields = (
        {"slot_key": key, "state": "LOADED", "presence_basis": "sensor"}
        if table == "printer_material_slots"
        else {"tool_key": key}
    )
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            table,
            id=row_id,
            printer_id=1,
            label=key,
            source=source,
            **fields,
        )


def _sources(engine: Engine, table: str) -> list[str]:
    with engine.connect() as connection:
        rows = connection.execute(text(f"SELECT source FROM {table} ORDER BY id"))
        return [row[0] for row in rows]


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
        url = fresh_postgres_database("elegoo_canvas_slots")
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
            provider="elegoo_centauri",
            status="READY",
        )
    for table in TABLES:
        for row_id, source in enumerate(_FEEDS, start=1):
            _add(engine, table, row_id, source)
    try:
        yield engine, url
    finally:
        engine.dispose()


@pytest.mark.parametrize("table", TABLES)
class TestElegooCanvasSlotsMigration:
    def test_upgrade_accepts_a_canvas_beside_the_recorded_rows(
        self, installed: tuple[Engine, str], table: str
    ) -> None:
        engine, url = installed

        command.upgrade(_alembic_config(url), REVISION)
        _add(engine, table, 20, "elegoo_canvas")

        assert _sources(engine, table) == [*_FEEDS, "elegoo_canvas"]

    def test_upgrade_still_refuses_an_unknown_source(
        self, installed: tuple[Engine, str], table: str
    ) -> None:
        engine, url = installed
        command.upgrade(_alembic_config(url), REVISION)

        with pytest.raises(IntegrityError):
            _add(engine, table, 20, "mystery_box")

    def test_downgrade_drops_only_the_canvas(
        self, installed: tuple[Engine, str], table: str
    ) -> None:
        engine, url = installed
        command.upgrade(_alembic_config(url), REVISION)
        _add(engine, table, 20, "elegoo_canvas")

        command.downgrade(_alembic_config(url), PREVIOUS)

        assert _sources(engine, table) == _FEEDS
        with pytest.raises(IntegrityError):
            _add(engine, table, 21, "elegoo_canvas")
