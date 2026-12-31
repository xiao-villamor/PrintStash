"""No printer has a bed label after the upgrade, and undoing it keeps the printers."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "8ed0949daf44"
REVISION = "481f3aa1c441"
LABELS = "printer_bed_labels"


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
        url = fresh_postgres_database("printer_bed_labels")
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        url = sqlite_at_revision(PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        for printer_id in (1, 2):
            seed_schema_row(
                connection,
                "printers",
                id=printer_id,
                name=f"Printer {printer_id}",
                provider="moonraker",
                status="READY",
            )
    try:
        yield engine, url
    finally:
        engine.dispose()


def _label(engine: Engine, printer_id: int, digest: str) -> None:
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            LABELS,
            printer_id=printer_id,
            token="x",
            token_hash=digest,
            access="label",
        )


class TestPrinterBedLabelsMigration:
    def test_upgrade_gives_no_printer_a_label(self, installed) -> None:
        engine, url = installed

        command.upgrade(_alembic_config(url), REVISION)

        with engine.connect() as connection:
            assert connection.execute(text(f"SELECT * FROM {LABELS}")).all() == []

    def test_upgrade_never_lets_two_printers_share_a_token(self, installed) -> None:
        engine, url = installed
        command.upgrade(_alembic_config(url), REVISION)
        _label(engine, 1, "a" * 64)

        with pytest.raises(IntegrityError):
            _label(engine, 2, "a" * 64)

    def test_existing_labels_keep_photos_private(self, installed) -> None:
        engine, url = installed
        command.upgrade(_alembic_config(url), "a201a28b6c2d")
        _label(engine, 1, "b" * 64)

        command.upgrade(_alembic_config(url), "94c0ea53752d")

        with engine.connect() as connection:
            assert connection.execute(
                text(f"SELECT token_hash, photo_access FROM {LABELS}")
            ).one() == ("b" * 64, "hidden")

    def test_downgrade_keeps_the_printers(self, installed) -> None:
        engine, url = installed
        command.upgrade(_alembic_config(url), REVISION)
        _label(engine, 1, "a" * 64)

        command.downgrade(_alembic_config(url), PREVIOUS)

        assert not inspect(engine).has_table(LABELS)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM printers")).one() == (
                2,
            )
