"""Restrict user overrides to the controls the plate editor and Orca agree on."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from presets import PROCESS

from orca_engine.settings import apply_settings, read_settings


class TestReadSettings:
    def test_decodes_native_flags(self):
        actual = read_settings(PROCESS)

        assert actual["enable_arc_fitting"] is True
        assert actual["enable_support"] is False
        assert actual["sparse_infill_density"] == 15
        assert actual["outer_wall_speed"] == 200

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("outer_wall_speed", []),
            ("layer_height", None),
            ("seam_position", "other"),
            ("sparse_infill_density", "20"),
            ("enable_support", 2),
            ("enable_arc_fitting", "unknown"),
            ("wall_loops", "NaN"),
            ("brim_width", "-1"),
        ],
    )
    def test_rejects_unrepresentable_defaults(self, key, value):
        with pytest.raises(ValueError, match=key):
            read_settings(PROCESS | {key: value})


class TestApplySettings:
    def test_applies_settings(self):
        changes = {
            "layer_height": 0.16,
            "seam_position": "back",
            "wall_generator": "arachne",
            "enable_arc_fitting": False,
            "wall_loops": 8,
            "top_shell_layers": 0,
            "bottom_shell_layers": 20,
            "sparse_infill_density": 80,
            "sparse_infill_pattern": "gyroid",
            "initial_layer_speed": 5,
            "outer_wall_speed": 400,
            "inner_wall_speed": 1,
            "sparse_infill_speed": 110,
            "enable_support": True,
            "support_type": "normal(auto)",
            "support_threshold_angle": 90,
            "brim_type": "inner_only",
            "brim_width": 2.5,
            "skirt_loops": 20,
        }

        actual = apply_settings(PROCESS, changes)

        assert actual == {
            "layer_height": "0.16",
            "seam_position": "back",
            "wall_generator": "arachne",
            "enable_arc_fitting": "0",
            "wall_loops": "8",
            "top_shell_layers": "0",
            "bottom_shell_layers": "20",
            "sparse_infill_density": "80%",
            "sparse_infill_pattern": "gyroid",
            "initial_layer_speed": ["5", "5"],
            "outer_wall_speed": ["400", "400"],
            "inner_wall_speed": ["1", "1"],
            "sparse_infill_speed": ["110", "110"],
            "enable_support": "1",
            "support_type": "normal(auto)",
            "support_threshold_angle": "90",
            "brim_type": "inner_only",
            "brim_width": "2.5",
            "skirt_loops": "20",
        }

    @pytest.mark.parametrize("width", [1.5850829065075835, 5e-324, -0.0])
    def test_preserves_fractional_brim(self, width):
        applied = apply_settings(PROCESS, {"brim_width": width})

        assert read_settings(applied)["brim_width"] == width

    @settings(deadline=None)
    @given(
        walls=st.integers(1, 8),
        density=st.integers(0, 80),
        brim=st.floats(0, 30),
        support=st.booleans(),
        arcs=st.booleans(),
        speed=st.integers(1, 400),
    )
    def test_round_trips_supported_edits(
        self, walls, density, brim, support, arcs, speed
    ):
        values = {
            "wall_loops": walls,
            "sparse_infill_density": density,
            "brim_width": brim,
            "enable_support": support,
            "enable_arc_fitting": arcs,
            "outer_wall_speed": speed,
        }

        actual = read_settings(apply_settings(PROCESS, values))

        assert actual == read_settings(PROCESS) | values

    def test_preserves_defaults(self):
        native = PROCESS | {"adaptive_layer_height": "1"}
        values = read_settings(native)

        applied = apply_settings(native, values)

        assert applied == native

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("post_process", ["command"]),
            ("machine_start_gcode", "untrusted"),
            ("sparse_infill_density", 81),
            ("layer_height", 0.125),
            ("wall_loops", 0),
            ("wall_loops", 9),
            ("wall_loops", 2.0),
            ("top_shell_layers", True),
            ("support_type", "tree(manual)"),
            ("brim_width", float("nan")),
            ("outer_wall_speed", 401),
            ("inner_wall_speed", 0),
            ("enable_support", 1),
            ("enable_arc_fitting", "0"),
            ("brim_width", "12"),
            ("brim_width", 31),
            ("skirt_loops", -1),
        ],
    )
    def test_rejects_invalid_edits(self, key, value):
        with pytest.raises(ValueError):
            apply_settings(PROCESS, {key: value})
