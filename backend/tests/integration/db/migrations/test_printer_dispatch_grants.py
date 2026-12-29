"""An upgrade gives nobody permission to start an existing printer."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.db.migrate import _alembic_config
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "74c685cdd152"
REVISION = "4606228e76b3"


class TestPrinterDispatchGrantsMigration:
    def test_upgrades_a_watched_printer_without_a_grant(
        self, sqlite_at_revision: Callable[[str], str]
    ) -> None:
        url = sqlite_at_revision(PREVIOUS)
        engine = create_engine(url)
        with engine.begin() as connection:
            seed_schema_row(
                connection,
                "printers",
                id=1,
                name="Workshop K1",
                provider="creality_lan",
                creality_url="ws://k1.invalid:9999",
            )

        command.upgrade(_alembic_config(url), REVISION)

        with engine.connect() as connection:
            printers = connection.execute(text("SELECT id, creality_url FROM printers"))
            grants = connection.execute(text("SELECT * FROM printer_dispatch_grants"))
            assert [tuple(row) for row in printers] == [(1, "ws://k1.invalid:9999")]
            assert grants.all() == []

    def test_a_downgrade_keeps_the_printer(
        self, sqlite_at_revision: Callable[[str], str]
    ) -> None:
        url = sqlite_at_revision(REVISION)
        engine = create_engine(url)
        with engine.begin() as connection:
            seed_schema_row(
                connection,
                "printers",
                id=1,
                name="Workshop K1",
                provider="creality_lan",
            )
            seed_schema_row(
                connection,
                "printer_dispatch_grants",
                printer_id=1,
                address="ws://k1.invalid:9999",
                connection_digest="0" * 64,
                granted_by=None,
            )

        command.downgrade(_alembic_config(url), PREVIOUS)

        with engine.connect() as connection:
            assert connection.execute(text("SELECT id FROM printers")).scalar() == 1
            assert not inspect(connection).has_table("printer_dispatch_grants")
