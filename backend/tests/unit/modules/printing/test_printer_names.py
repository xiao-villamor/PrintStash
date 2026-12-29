"""A G-code fits a machine only when both names denote the same machine.

Two spellings of one machine must match, or a workshop sees nothing it can
print. Two similar machines must not, or a plate is offered to the wrong bed.
"""

import pytest

from app.db.models import PrinterProfile, PrinterProvider
from app.modules.printing.printer_names import machine_key, machine_keys
from tests.factories import printer_config


class TestMachineKey:
    @pytest.mark.parametrize(
        ("left", "right"),
        [
            pytest.param("MK4S", "Original Prusa MK4S", id="prusa-brand"),
            pytest.param("Prusa MK4", "mk4", id="case"),
            pytest.param("Bambu Lab P1S", "P1S", id="bambu-brand"),
            pytest.param("BL-P001", "Bambu Lab X1 Carbon", id="bambu-code"),
            pytest.param("C12", "Bambu Lab P1S", id="bambu-short-code"),
            pytest.param("O1C", "Bambu Lab H2C", id="bambu-new-family-code"),
            pytest.param("Voron  2.4 ", "voron 2.4", id="spacing"),
        ],
    )
    def test_equates_spellings_of_one_machine(self, left: str, right: str):
        assert machine_key(left) == machine_key(right)

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            pytest.param("MK4", "MK4S", id="revision"),
            pytest.param("Bambu Lab A1", "Bambu Lab A1 mini", id="size"),
            pytest.param("BL-P001", "BL-P002", id="code"),
        ],
    )
    def test_keeps_different_machines_apart(self, left: str, right: str):
        assert machine_key(left) != machine_key(right)

    def test_a_blank_name_has_no_key(self):
        assert machine_key("  ") == ""


class TestMachineKeys:
    def test_the_users_name_replaces_the_detected_one(self):
        printer = printer_config(
            "P", model_name="MK4S", provider_variant="elegoo_neptune4"
        )

        assert machine_keys(printer, None) == {"mk4s"}

    def test_the_cost_profile_adds_the_slicers_name(self):
        printer = printer_config("P", provider_variant="elegoo_neptune4")
        profile = PrinterProfile(name="N4", printer_model="Elegoo Neptune 4")

        assert machine_keys(printer, profile) == {
            "elegoo neptune 4 family",
            "elegoo neptune 4",
        }

    def test_a_name_saved_from_the_old_serial_table_is_ignored(self):
        printer = printer_config(
            "P",
            provider=PrinterProvider.BAMBU_LAN,
            bambu_serial="00M00A000000000",
            detected_model="Bambu Lab P1P",
        )

        assert machine_keys(printer, None) == {"x1 carbon"}

    def test_a_printer_without_a_model_has_no_names(self):
        assert machine_keys(printer_config("P"), None) == frozenset()
