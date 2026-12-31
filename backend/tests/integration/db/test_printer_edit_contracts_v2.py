"""Direct edits to a fresh printer advance its settings version exactly once."""

import pytest
from sqlalchemy import text
from sqlmodel import Session

from app.db.models import PrinterProvider
from tests.factories.protocols import MakePrinter


class TestPrinterEditContracts:
    @pytest.mark.parametrize(
        ("name", "url"),
        [
            ("New name", "http://duet.invalid"),
            ("Duet", "http://replacement.invalid"),
            ("New name", "http://replacement.invalid"),
        ],
    )
    def test_versions_a_settings_edit_once(
        self, db_session: Session, make_printer: MakePrinter, name: str, url: str
    ) -> None:
        printer = make_printer(
            "Duet", provider=PrinterProvider.DUET, duet_url="http://duet.invalid"
        )
        version = printer.edit_version
        update = text("UPDATE printers SET name=:name, duet_url=:url WHERE id=:id")
        values = {"id": printer.id, "name": name, "url": url}

        db_session.connection().execute(update, values)
        db_session.refresh(printer)
        assert printer.edit_version == version + 1

        db_session.connection().execute(update, values)
        db_session.refresh(printer)
        assert printer.edit_version == version + 1
