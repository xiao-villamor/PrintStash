"""One table names every Bambu family, so no two readers can disagree.

A serial number read as the wrong model shows a wrong name, assigns feeds to a
machine that takes another format, and starts a print with an address it does
not understand. The prefixes come from Bambu Lab's own serial number guide.
"""

import pytest

from printstash_core.printers.bambu_families import (
    FAMILIES,
    StartAddress,
    StartBlock,
    family_named_by,
    family_of,
    has_chamber_sensor,
    start_block,
)
from printstash_core.printers.bambu_feeds import supported_printer


class TestFamilyOf:
    @pytest.mark.parametrize(
        ("prefix", "name"),
        [
            ("00M", "Bambu Lab X1 Carbon"),
            ("00W", "Bambu Lab X1"),
            ("03W", "Bambu Lab X1E"),
            ("01S", "Bambu Lab P1P"),
            ("01P", "Bambu Lab P1S"),
            ("030", "Bambu Lab A1 mini"),
            ("039", "Bambu Lab A1"),
            ("26A", "Bambu Lab A2L"),
            ("22E", "Bambu Lab P2S"),
            ("093", "Bambu Lab H2S"),
            ("094", "Bambu Lab H2D"),
            ("239", "Bambu Lab H2D Pro"),
            ("31B", "Bambu Lab H2C"),
            ("20P", "Bambu Lab X2D"),
            ("32X", "Bambu Lab H3C"),
            ("331", "Bambu Lab P3C"),
        ],
    )
    def test_names_the_model_behind_a_serial(self, prefix, name):
        family = family_of(f"{prefix}00A000000000")
        assert family is not None
        assert family.name == name

    def test_reads_a_serial_typed_in_lower_case(self):
        family = family_of(" 00m00a000000000")
        assert family is not None
        assert family.model == "X1 Carbon"

    @pytest.mark.parametrize("serial", ["", "01", "ZZZ00A000000000"])
    def test_an_unlisted_serial_has_no_family(self, serial):
        assert family_of(serial) is None


class TestFamilyNamedBy:
    @pytest.mark.parametrize(
        ("code", "model"),
        [
            ("BL-P001", "X1 Carbon"),
            ("3dprinter-x1", "X1"),
            ("O1C2", "H2C"),
            ("N7", "P2S"),
        ],
    )
    def test_reads_the_code_a_printer_announces(self, code, model):
        family = family_named_by(code)
        assert family is not None
        assert family.model == model

    def test_an_unlisted_code_has_no_family(self):
        assert family_named_by("Z9") is None


class TestFamilies:
    def test_no_serial_prefix_names_two_families(self):
        assert len({family.serial_prefix for family in FAMILIES}) == len(FAMILIES)

    def test_no_code_names_two_families(self):
        codes = [code for family in FAMILIES for code in family.codes]
        assert len(set(codes)) == len(codes)

    def test_new_single_nozzle_machines_start_from_their_storage(self):
        models = {
            family.model
            for family in FAMILIES
            if family.start_address is StartAddress.STORAGE
            and not family.several_nozzles
        }
        assert models == {"P2S", "H2S"}

    def test_names_the_models_without_a_chamber_sensor(self):
        models = {family.model for family in FAMILIES if not family.chamber_sensor}
        assert models == {"P1P", "P1S", "A1 mini", "A1", "A2L"}


class TestHasChamberSensor:
    @pytest.mark.parametrize(
        ("prefix", "reports"),
        [("00M", True), ("093", True), ("01P", False), ("039", False), ("ZZZ", False)],
    )
    def test_trusts_the_older_reading_only_from_a_known_sensor(self, prefix, reports):
        assert has_chamber_sensor(f"{prefix}00A000000000") is reports


class TestStartBlock:
    @pytest.mark.parametrize("prefix", ["094", "239", "31B", "20P", "32X", "331"])
    def test_blocks_machines_with_several_nozzles(self, prefix):
        assert start_block(f"{prefix}00A000000000") is StartBlock.SEVERAL_NOZZLES

    @pytest.mark.parametrize("prefix", ["00M", "00W", "03W", "01S", "01P", "030"])
    def test_allows_machines_with_one_nozzle(self, prefix):
        assert start_block(f"{prefix}00A000000000") is None

    def test_blocks_a_model_nobody_listed(self):
        assert start_block("ZZZ00A000000000") is StartBlock.UNKNOWN_MODEL


class TestSupportedPrinter:
    @pytest.mark.parametrize(
        "prefix", ["00M", "00W", "03W", "01S", "01P", "030", "039", "22E", "093"]
    )
    def test_assigns_feeds_on_a_known_ams(self, prefix):
        assert supported_printer(f"{prefix}00A000000000")

    @pytest.mark.parametrize("prefix", ["31B", "094", "26A", "ZZZ"])
    def test_assigns_no_feeds_elsewhere(self, prefix):
        assert not supported_printer(f"{prefix}00A000000000")
