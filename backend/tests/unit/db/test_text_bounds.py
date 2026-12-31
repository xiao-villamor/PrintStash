"""The limit a bounded text column declares, read from its model.

Boundary checks compare external text with the column it is headed for
(#633). Reading the limit from the model keeps one definition of it.
"""

from __future__ import annotations

import pytest

from app.db.models import Collection, Metadata
from app.db.text_bounds import column_length, fits


class TestColumnLength:
    def test_reads_the_declared_length(self) -> None:
        assert column_length(Collection.slug) == 128

    def test_refuses_an_unbounded_column(self) -> None:
        with pytest.raises(TypeError, match="no declared length"):
            column_length(Metadata.printer_model)


class TestFits:
    def test_accepts_a_value_at_the_limit(self) -> None:
        assert fits(Collection.slug, "s" * 128)

    def test_refuses_a_value_past_the_limit(self) -> None:
        assert not fits(Collection.slug, "s" * 129)
