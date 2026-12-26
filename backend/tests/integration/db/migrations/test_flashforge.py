"""Old connections and edit protection survive adding native LAN providers."""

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

PREVIOUS = "af2f6fec2d5c"
REVISION = "39a518949a92"
_LEGACY = ("MOONRAKER", "PRUSALINK", "ELEGOO_CENTAURI", "BAMBU_LAN", "OCTOPRINT")


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def upgraded(request, sqlite_at_revision) -> Iterator[tuple[Engine, str]]:
    if request.param == "postgresql":
        url = fresh_postgres_database("flashforge")
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        url = sqlite_at_revision(PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as conn:
            for i, provider in enumerate(_LEGACY, 1):
                seed_schema_row(
                    conn,
                    "printers",
                    id=i,
                    name=f"Bench {i}",
                    provider=provider,
                    api_key="legacy-secret" if provider == "MOONRAKER" else None,
                    provider_variant={
                        "MOONRAKER": "elegoo_neptune4",
                        "PRUSALINK": "generic",
                        "ELEGOO_CENTAURI": "elegoo_centauri_carbon_2",
                        "BAMBU_LAN": "elegoo_centauri_carbon",
                        "OCTOPRINT": "elegoo_neptune4",
                    }[provider],
                    status="READY",
                    edit_version=7,
                )
            seed_schema_row(
                conn,
                "printer_material_slots",
                id=1,
                printer_id=1,
                slot_key="spool-holder",
                label="Holder",
                state="LOADED",
                source="manual",
            )
        command.upgrade(_alembic_config(url), REVISION)
        yield engine, url
    finally:
        engine.dispose()


class TestFlashForgeMigration:
    def test_normalizes_stale_setup_variants(self, upgraded):
        engine, _ = upgraded
        with engine.connect() as conn:
            assert conn.scalars(
                text("SELECT provider_variant FROM printers ORDER BY id")
            ).all() == [
                "elegoo_neptune4",
                "generic",
                "elegoo_centauri_carbon_2",
                None,
                None,
            ]

    def test_preserves_existing_printer_connections(self, upgraded):
        engine, _ = upgraded
        with engine.connect() as conn:
            assert (
                conn.scalar(text("SELECT api_key FROM printers WHERE id=1"))
                == "legacy-secret"
            )
            rows = conn.execute(
                text(
                    "SELECT id, name, provider, edit_version, flashforge_url, flashforge_serial, flashforge_check_code, creality_url, duet_url, duet_password, ultimaker_url, raise3d_url, raise3d_password FROM printers ORDER BY id"
                )
            ).all()
            assert rows == [
                (i, f"Bench {i}", name.lower(), 7, *([None] * 9))
                for i, name in enumerate(_LEGACY, 1)
            ]
            assert conn.execute(
                text("SELECT printer_id, slot_key FROM printer_material_slots")
            ).one() == (1, "spool-holder")

    def test_tracks_flashforge_connection_changes(self, upgraded):
        engine, _ = upgraded
        with engine.begin() as conn:
            conn.execute(text("UPDATE printers SET last_error='Offline' WHERE id=1"))
            assert (
                conn.scalar(text("SELECT edit_version FROM printers WHERE id=1")) == 7
            )
            for index, field in enumerate(
                (
                    "flashforge_url",
                    "flashforge_serial",
                    "flashforge_check_code",
                    "creality_url",
                    "duet_url",
                    "duet_password",
                    "ultimaker_url",
                    "raise3d_url",
                    "raise3d_password",
                ),
                8,
            ):
                conn.execute(text(f"UPDATE printers SET {field}='edited' WHERE id=1"))
                assert (
                    conn.scalar(text("SELECT edit_version FROM printers WHERE id=1"))
                    == index
                )

    def test_restores_original_provider_names_on_downgrade(self, upgraded):
        engine, url = upgraded
        command.downgrade(_alembic_config(url), PREVIOUS)
        with engine.begin() as conn:
            providers = conn.scalars(
                text("SELECT provider FROM printers ORDER BY id")
            ).all()
            assert tuple(providers) == _LEGACY
            conn.execute(text("UPDATE printers SET name='Updated' WHERE id=1"))
            assert (
                conn.scalar(text("SELECT edit_version FROM printers WHERE id=1")) == 8
            )

    def test_preserves_an_existing_history_position(self, sqlite_at_revision):
        url = sqlite_at_revision(PREVIOUS)
        engine = create_engine(normalize_database_url(url))
        try:
            with engine.begin() as conn:
                seed_schema_row(
                    conn,
                    "printers",
                    id=1,
                    name="SV06 ACE",
                    provider="MOONRAKER",
                    status="READY",
                )
                conn.execute(
                    text(
                        "INSERT INTO printer_history_syncs (printer_id, cursor) VALUES (1, '2024-10-26 07:27:49.608702')"
                    )
                )
            command.upgrade(_alembic_config(url), REVISION)
            with engine.connect() as conn:
                assert conn.execute(
                    text("SELECT cursor, cursor_run_id FROM printer_history_syncs")
                ).one() == ("2024-10-26 07:27:49.608702", None)
        finally:
            engine.dispose()

    def test_refuses_an_unknown_provider(self, upgraded):
        engine, _ = upgraded
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("UPDATE printers SET provider='unknown' WHERE id=1"))

    def test_refuses_to_discard_a_flashforge_printer(self, upgraded):
        engine, url = upgraded
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE printers SET provider='flashforge', flashforge_serial='test' WHERE id=1"
                )
            )
        with pytest.raises(RuntimeError, match="Flashforge"):
            command.downgrade(_alembic_config(url), PREVIOUS)
        with engine.connect() as conn:
            assert (
                conn.scalar(text("SELECT flashforge_serial FROM printers WHERE id=1"))
                == "test"
            )

    @pytest.mark.parametrize(
        "field",
        [
            "creality_url",
            "duet_url",
            "duet_password",
            "ultimaker_url",
            "raise3d_url",
            "raise3d_password",
        ],
    )
    def test_protects_native_connection_data(self, upgraded, field):
        engine, url = upgraded
        with engine.begin() as conn:
            conn.execute(text(f"UPDATE printers SET {field}='preserve' WHERE id=1"))

        with pytest.raises(RuntimeError, match="Cannot downgrade"):
            command.downgrade(_alembic_config(url), PREVIOUS)
        with engine.connect() as conn:
            assert (
                conn.scalar(text(f"SELECT {field} FROM printers WHERE id=1"))
                == "preserve"
            )
