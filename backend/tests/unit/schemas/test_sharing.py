"""The print request form as the server reads it.

The owner reads what a stranger typed, so characters that hide or reorder text are
dropped, blank optional fields count as absent, and only the message keeps lines.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from app.schemas.sharing import PrintRequestCreate


def _wish(**fields: Any) -> PrintRequestCreate:
    return PrintRequestCreate.model_validate(
        {"request_key": uuid4(), "name": "Robin", "quantity": 1, **fields}
    )


class TestPrintRequestCreate:
    @pytest.mark.parametrize("field", ["contact", "material_wish", "message"])
    def test_reads_a_blank_field_as_absent(self, field: str) -> None:
        assert getattr(_wish(**{field: "  \n "}), field) is None

    def test_keeps_the_lines_of_a_message(self) -> None:
        assert _wish(message=" one\r\ntwo ").message == "one\ntwo"

    def test_puts_a_name_on_one_line(self) -> None:
        assert _wish(name="Ro\nbin\x00").name == "Robin"

    def test_drops_characters_that_reorder_text(self) -> None:
        assert _wish(message="abc\u202edef\u2066").message == "abcdef"

    def test_keeps_markup_as_plain_text(self) -> None:
        assert _wish(message="<b>hi</b>").message == "<b>hi</b>"
