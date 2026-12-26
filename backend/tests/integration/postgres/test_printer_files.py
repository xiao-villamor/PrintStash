"""PostgreSQL ranks the same revision for each name a printer reports.

The sync picks a revision by window functions over the stored filename and its
lower case. PostgreSQL folds every letter and SQLite only ASCII, so a file with an
accent in its name could match on one database and stay unknown on the other.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlmodel import Session, create_engine

from app.db.migrate import run_migrations
from app.db.models import FileType
from app.db.url import normalize_database_url
from app.modules.printing.printer_files import sync_printer_files
from tests.containers import fresh_postgres_database
from tests.factories import build_file, build_model, build_printer


@pytest.fixture
def vault() -> Iterator[Session]:
    url = fresh_postgres_database("printer_files")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


class TestSyncPrinterFiles:
    def test_matches_each_name_to_its_revision(self, vault: Session) -> None:
        stored = {
            name: build_file(
                vault,
                build_model(vault),
                filename=name,
                file_type=FileType.GCODE,
                size_bytes=10,
            ).id
            for name in ("Plain.gcode", "Ñandú.gcode.3mf", "twin.gcode.3mf")
        }
        build_file(
            vault,
            build_model(vault),
            filename="TWIN.gcode.3mf",
            file_type=FileType.GCODE,
            size_bytes=10,
        )
        remote = ["PLAIN.gcode", "sub/ñandú.gcode", "twin.gcode"]

        rows = sync_printer_files(
            vault,
            printer_id=build_printer(vault).id,
            remote_files=[{"path": name, "size": 999} for name in remote],
        )

        assert {row.remote_filename: (row.file_id, row.matched_by) for row in rows} == {
            "PLAIN.gcode": (stored["Plain.gcode"], "filename"),
            "sub/ñandú.gcode": (stored["Ñandú.gcode.3mf"], "sliced_archive"),
            "twin.gcode": (None, "external"),
        }
