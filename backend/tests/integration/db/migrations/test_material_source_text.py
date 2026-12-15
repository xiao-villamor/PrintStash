"""Recorded feeds keep their source when it moves from a native enum to TEXT."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "76f146557fe9"
REVISION = "19ce525a74b8"


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def legacy_feeds(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Engine, str]]:
    url = (
        fresh_postgres_database("material_source_text")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'material-source.sqlite'}"
    )
    config = _alembic_config(url)
    if request.param == "postgresql":
        # The historical baseline cannot create the files/models FK cycle on
        # PostgreSQL. Install the current schema and step back instead.
        run_migrations(url)
        command.downgrade(config, PREVIOUS)
    else:
        command.upgrade(config, PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            "printers",
            id=1,
            name="Workshop",
            provider="BAMBU_LAN",
            status="READY",
        )
        for slot_id, (source, key) in enumerate(
            (
                ("MANUAL", "spool-holder"),
                ("BAMBU_AMS", "ams:0:1"),
                ("MOONRAKER_SPOOLMAN", "tool0"),
            ),
            start=1,
        ):
            seed_schema_row(
                connection,
                "printer_material_slots",
                id=slot_id,
                printer_id=1,
                slot_key=key,
                label=key,
                state="LOADED",
                source=source,
                spool_id=slot_id * 10,
            )
        seed_schema_row(
            connection,
            "printer_tools",
            id=1,
            printer_id=1,
            tool_key="tool0",
            label="Tool 0",
            source="BAMBU_AMS",
            nozzle_diameter_mm=0.4,
        )
    try:
        yield engine, url
    finally:
        engine.dispose()


def _slots(engine: Engine) -> list[tuple[str, str, int]]:
    with engine.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT slot_key, source, spool_id FROM printer_material_slots "
                    "ORDER BY id"
                )
            )
        ]


class TestMaterialSourceTextMigration:
    def test_upgrade_keeps_each_feed_source(
        self, legacy_feeds: tuple[Engine, str]
    ) -> None:
        engine, url = legacy_feeds
        command.upgrade(_alembic_config(url), REVISION)

        assert _slots(engine) == [
            ("spool-holder", "manual", 10),
            ("ams:0:1", "bambu_ams", 20),
            ("tool0", "moonraker_spoolman", 30),
        ]
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT source, nozzle_diameter_mm FROM printer_tools")
            ).one() == ("bambu_ams", 0.4)

    def test_upgrade_accepts_a_qidi_box_feed(
        self, legacy_feeds: tuple[Engine, str]
    ) -> None:
        engine, url = legacy_feeds
        command.upgrade(_alembic_config(url), REVISION)

        with engine.begin() as connection:
            seed_schema_row(
                connection,
                "printer_material_slots",
                id=4,
                printer_id=1,
                slot_key="qidi_box:0:1",
                label="Box 1 slot 1",
                state="LOADED",
                source="qidi_box",
            )

        assert ("qidi_box:0:1", "qidi_box", None) in _slots(engine)

    def test_upgrade_defaults_a_new_tool_to_a_manual_source(
        self, legacy_feeds: tuple[Engine, str]
    ) -> None:
        engine, url = legacy_feeds
        command.upgrade(_alembic_config(url), REVISION)

        with engine.begin() as connection:
            default = connection.execute(
                text(
                    "INSERT INTO printer_tools (id, printer_id, tool_key, label, "
                    "created_at, updated_at) VALUES (2, 1, 'tool1', 'Tool 1', "
                    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING source"
                )
            ).scalar_one()

        assert default == "manual"

    def test_upgrade_refuses_a_legacy_source_label(
        self, legacy_feeds: tuple[Engine, str]
    ) -> None:
        engine, url = legacy_feeds
        command.upgrade(_alembic_config(url), REVISION)

        with pytest.raises(IntegrityError), engine.begin() as connection:
            seed_schema_row(
                connection,
                "printer_material_slots",
                id=5,
                printer_id=1,
                slot_key="legacy",
                label="Legacy",
                state="LOADED",
                source="MANUAL",
            )

    def test_downgrade_restores_the_previous_labels(
        self, legacy_feeds: tuple[Engine, str]
    ) -> None:
        engine, url = legacy_feeds
        config = _alembic_config(url)
        command.upgrade(config, REVISION)
        with engine.begin() as connection:
            seed_schema_row(
                connection,
                "printer_material_slots",
                id=4,
                printer_id=1,
                slot_key="qidi_box:0:1",
                label="Box 1 slot 1",
                state="LOADED",
                source="qidi_box",
            )

        command.downgrade(config, PREVIOUS)

        assert _slots(engine) == [
            ("spool-holder", "MANUAL", 10),
            ("ams:0:1", "BAMBU_AMS", 20),
            ("tool0", "MOONRAKER_SPOOLMAN", 30),
        ]
        command.upgrade(config, REVISION)
        assert _slots(engine)[1] == ("ams:0:1", "bambu_ams", 20)
