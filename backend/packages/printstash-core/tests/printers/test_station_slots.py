"""What a station reports must fit the database, or the slots would look current."""

from __future__ import annotations

import pytest

from printstash_core.printers.station_slots import reported_name, reported_spool


class TestReportedName:
    @pytest.mark.parametrize(
        ("value", "name"),
        [
            pytest.param("PL\0A", "PLA", id="nul"),
            pytest.param("PLA \ud800", "PLA", id="lone-surrogate"),
            pytest.param("none\0", None, id="absent-with-nul"),
            pytest.param("P" * 128, "P" * 128, id="longest"),
            pytest.param("P" * 129, "P" * 128, id="too-long"),
            pytest.param("耗材", "耗材", id="other-script"),
        ],
    )
    def test_keeps_only_what_a_database_stores(
        self, value: str, name: str | None
    ) -> None:
        assert reported_name(value) == name


class TestReportedSpool:
    @pytest.mark.parametrize(
        ("number", "spool"),
        [
            pytest.param(1, 1, id="first"),
            pytest.param(2**31 - 1, 2**31 - 1, id="largest"),
            pytest.param(2**31, None, id="too-large"),
            pytest.param(0, None, id="zero"),
        ],
    )
    def test_accepts_a_number_a_database_stores(
        self, number: int, spool: int | None
    ) -> None:
        assert reported_spool(number) == spool
