"""Only complete plain G-code evidence can establish single-roll stock demand."""

from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest

from printstash_core.gcode.print_demand import read_print_demand

FIXTURES = Path(__file__).resolve().parents[4] / "tests" / "fixtures"
SCALAR = b"; filament used [g] = 6.8\n"


def _inspect(tmp_path, source, **options):
    path = tmp_path / "source.gcode"
    path.write_bytes(source)
    options.setdefault("source_sha256", sha256(source).hexdigest())
    return read_print_demand(path, **options)


class TestPlainGcodeDemand:
    @pytest.mark.parametrize(
        ("source", "expected", "tool"),
        [
            (SCALAR + b"G28\nG1 Z0.2 F300", "6.8", None),
            (
                SCALAR + b"G90\nG21\nM82\nM104 S210\nM140 S60\nM190 S60\n"
                b"M109 S210\nG28\nG92 E0\nG1 X10 Y10 E1\nM106 S0\n"
                b"SET_VELOCITY_LIMIT ACCEL=500 ACCEL_TO_DECEL=250\nM84\n",
                "6.8",
                None,
            ),
            (
                SCALAR + b'; Filament: PLA\nM862.3 P "MK4"\nM862.1 P0.4 A0 F0\n'
                b"M862.4 P6.0.0\nM115 U6.0.0+14930\nM555 X10 Y10 W50 H50\nG28 W\n",
                "6.8",
                None,
            ),
            (SCALAR + b"G28\nT2\nG1 E0.2\nT2 ; same tool\n", "6.8", 2),
            (SCALAR + b"G1 E0.2\nT0\nG1 E0.4\nT0\n", "6.8", 0),
            (SCALAR + b"g1x10y10e1\r\n; T5 and M600 are comments\r\n", "6.8", None),
        ],
    )
    def test_accepts_ordinary_single_roll_source(
        self, tmp_path, source, expected, tool
    ):
        demand = _inspect(tmp_path, source)

        assert demand is not None
        assert (demand.grams, demand.tool_index) == (Decimal(expected), tool)

    def test_accepts_prusa_fixture(self):
        path = FIXTURES / "real_prusa_mk4_spatula.gcode"

        demand = read_print_demand(
            path, source_sha256=sha256(path.read_bytes()).hexdigest()
        )

        assert demand is not None
        assert demand.grams == Decimal("10.55")

    @pytest.mark.parametrize(
        "source",
        [
            SCALAR,
            b"; total filament used [g] = 6.8\nG28\n",
            b"; filament used [g] = 6.8, 0\nG28\n",
            b"; filament used [g] = 6.8; 0\nG28\n",
            b"; filament used [g] = Infinity\nG28\n",
            b"; filament used [g] = 6.8x\nG28\n",
            b"; filament used [g] = 0\nG28\n",
            SCALAR + b"; total filament weight [g]: 60\nG28\n",
            SCALAR + b"; filament used [g] = 6.8, 0\nG28\n",
            SCALAR + b"; total filament  weight [g] = 6.8, 0\nG28\n",
            SCALAR + b"; filament_type = PLA;PETG\nG28\n",
            SCALAR + b"; filament: 1, 2\nG28\n",
            SCALAR + b"T0\nG1 E0.2\nT1\nG1 E0.4\n",
            SCALAR + b"G1 E0.2\nT1\nG1 E0.4\n",
            SCALAR + b"G1 E0.2\nM600\nG1 E0.4\n",
            SCALAR + b"G1 X1 M600\n",
            SCALAR + b"G1 X1 T1\n",
            SCALAR + b"ACTIVATE_EXTRUDER EXTRUDER=extruder1\n",
            SCALAR + b"M98 Ptoolchange.g\n",
            SCALAR + b"START_PRINT EXTRUDER_TEMP=210\n",
            SCALAR + b"\x00\n",
            SCALAR + b"; ordinary comment\rT1\nG1 E0.2\n",
        ],
    )
    def test_refuses_ambiguous_source(self, tmp_path, source):
        assert _inspect(tmp_path, source) is None

    def test_accepts_orca_fixture_with_standard_startup(self, tmp_path):
        path = FIXTURES / "real_orca_ender3_benchy.gcode"
        source = (
            path.read_bytes()
            .replace(
                b"START_PRINT EXTRUDER_TEMP=210 BED_TEMP=55",
                b"M104 S210\nM140 S55\nG28\nM190 S55\nM109 S210",
            )
            .replace(b"PRINT_END", b"M104 S0\nM140 S0\nM84")
        )

        demand = _inspect(tmp_path, source)

        assert demand is not None
        assert demand.grams == Decimal("12.53")

    def test_refuses_orca_fixture_with_opaque_macros(self):
        path = FIXTURES / "real_orca_ender3_benchy.gcode"

        assert (
            read_print_demand(path, source_sha256=sha256(path.read_bytes()).hexdigest())
            is None
        )

    def test_detects_tool_change_outside_metadata_windows(self, tmp_path):
        header = SCALAR + b"T0\n" + b"G1 X1 E1\n" * 8000
        footer = b"G1 X1 E1\n" * 8000

        assert _inspect(tmp_path, header + b"T1\n" + footer) is None

    @pytest.mark.parametrize(
        ("source", "options"),
        [
            (SCALAR + b"G28\n", {"max_bytes": len(SCALAR)}),
            (SCALAR + b";" + b"x" * (64 * 1024) + b"\nG28\n", {}),
            (SCALAR + b"G28\n", {"source_sha256": "0" * 64}),
            (b"GCDE\x01\x00\x00\x00\n" + SCALAR, {}),
        ],
    )
    def test_refuses_incomplete_scan(self, tmp_path, source, options):
        assert _inspect(tmp_path, source, **options) is None
