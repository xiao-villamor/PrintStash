"""The error that stopped a Bambu print names its cause only when the code does.

"Needs you" shows this cause to a person who is not beside the printer, so a wrong one
sends them to fix a part that is fine.
"""

from __future__ import annotations

import pytest

from printstash_core.printers import bambu_faults
from printstash_core.printers.faults import FaultCause, FaultPart


class TestStoppingFault:
    @pytest.mark.parametrize(
        ("error", "fault"),
        [
            pytest.param(
                0x07008011, ("0700_8011", FaultCause.FILAMENT_RUNOUT), id="runout"
            ),
            pytest.param(
                str(0x05008051), ("0500_8051", FaultCause.WRONG_BUILD_PLATE), id="plate"
            ),
            pytest.param(0x03008003, ("0300_8003", None), id="cause-not-known"),
        ],
    )
    def test_reads_a_print_error(self, error, fault):
        assert bambu_faults.stopping_fault(error) == fault

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(0, id="none"),
            pytest.param(None, id="absent"),
            pytest.param("door", id="not-a-code"),
            pytest.param(0x0300400C, id="cancelled-by-a-person"),
        ],
    )
    def test_finds_no_fault_without_an_error(self, error):
        assert bambu_faults.stopping_fault(error) is None


class TestStoppingPart:
    @pytest.mark.parametrize(
        ("error", "part"),
        [(0x07008011, FaultPart.AMS), (0x7F008011, None), (0, None)],
    )
    def test_names_the_part_the_code_is_about(self, error, part):
        assert bambu_faults.stopping_part(error) is part
