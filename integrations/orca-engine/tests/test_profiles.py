"""A profile is usable only with a complete approved chain and compatible hardware."""

import json
from pathlib import Path

import pytest

from orca_engine.profiles import load_profile


def edit(bundle: Path, kind: str, **settings):
    path = bundle / f"{kind}.json"
    path.write_text(json.dumps(json.loads(path.read_bytes()) | settings))


def parent(bundle: Path, number: int, name: str, **settings):
    path = bundle / "parents" / f"process-{number}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"name": name, "type": "process"} | settings))


class TestLoadProfile:
    def test_resolves_chain(self, bundle):
        edit(bundle, "process", inherits="A", wall_loops="6")
        parent(bundle, 1, "A", inherits="B", wall_loops="3", support_speed="50")
        parent(bundle, 2, "B", inherits="C", support_speed="40")
        parent(bundle, 3, "C", bridge_speed="30")

        profile = load_profile(bundle)

        assert profile.process["inherits"] == ""
        assert profile.process["wall_loops"] == "6"
        assert profile.process["support_speed"] == "50"
        assert profile.process["bridge_speed"] == "30"
        assert len(profile.parents["process"]) == 3

    def test_reports_gcode_origin(self, bundle):
        edit(
            bundle,
            "machine",
            printable_area=["-60x-65", "60x-65", "60x65", "-60x65"],
            extruder_offset=["-1.5x2"],
        )

        bed = load_profile(bundle).describe("desk")["bed"]

        assert bed == {
            "width": 120,
            "depth": 130,
            "height": 140,
            "origin_x": -58.5,
            "origin_y": -67,
            "exclusions": [],
        }

    def test_projects_exclusions_in_plate_coordinates(self, bundle):
        edit(
            bundle,
            "machine",
            printable_area=["-50x-40", "70x-40", "70x90", "-50x90"],
            extruder_offset=["4x-3"],
            bed_exclude_area=["23x6", "25x6", "25x8", "23x8"],
            bed_exclude_volumes="0..6;-43x22,-25x20,-31x27",
        )

        bed = load_profile(bundle).describe("desk")["bed"]

        assert bed["exclusions"] == [
            {"left": 13, "front": -19, "right": 15, "back": -17},
            {"left": -53, "front": -5, "right": -35, "back": 2},
        ]

    def test_exposes_skirt_distance(self, bundle):
        edit(bundle, "process", skirt_distance="3.75")

        profile = load_profile(bundle).describe("desk")

        assert profile["skirt_distance_mm"] == 3.75

    @pytest.mark.parametrize(
        ("low", "high", "expected"),
        [
            ("0.08", "0.32", [0.12, 0.16, 0.2, 0.24, 0.28]),
            ("0.16", "0.24", [0.16, 0.2, 0.24]),
            ("0.159", "0.239", [0.16, 0.2]),
            ("0.20", "0.20", [0.2]),
        ],
        ids=["wide", "inclusive", "between", "single"],
    )
    def test_reports_compatible_layer_heights(self, bundle, low, high, expected):
        edit(bundle, "machine", min_layer_height=[low], max_layer_height=[high])

        profile = load_profile(bundle)

        assert profile.describe("desk")["layer_heights_mm"] == expected

    def test_preserves_separate_initial_height(self, bundle):
        edit(
            bundle,
            "machine",
            nozzle_diameter=["0.6"],
            printer_variant="0.6",
            min_layer_height=["0.12"],
            max_layer_height=["0.42"],
        )
        edit(bundle, "process", initial_layer_print_height="0.3")

        profile = load_profile(bundle).apply({"layer_height": 0.12}).describe("desk")

        assert profile["initial_layer_height_mm"] == 0.3
        assert profile["defaults"]["layer_height"] == 0.12
        assert profile["layer_heights_mm"] == [0.12, 0.16, 0.2, 0.24, 0.28]

    @pytest.mark.parametrize("height", [0.12, 0.28, 0.18])
    def test_rejects_unavailable_layer_override(self, bundle, height):
        edit(bundle, "machine", min_layer_height=["0.16"], max_layer_height=["0.24"])
        profile = load_profile(bundle)

        with pytest.raises(ValueError, match="layer"):
            profile.apply({"layer_height": height})

    @pytest.mark.parametrize(
        ("low", "high", "height", "initial"),
        [
            ("0.16", "0.24", "0.12", "0.2"),
            ("0.16", "0.24", "0.2", "0.26"),
            ("0.16", "0.4", "0.2", "0.2"),
            ("0.17", "0.19", "0.18", "0.18"),
        ],
        ids=["default", "initial", "nozzle", "empty"],
    )
    def test_rejects_incompatible_profile_heights(
        self, bundle, low, high, height, initial
    ):
        edit(bundle, "machine", min_layer_height=[low], max_layer_height=[high])
        edit(bundle, "process", layer_height=height, initial_layer_print_height=initial)

        with pytest.raises(ValueError, match="layer"):
            load_profile(bundle)

    def test_reserves_volume_footprint(self, bundle):
        edit(
            bundle,
            "machine",
            bed_exclude_volumes="0..6;80x0,100x10,120x0|0..1;0x4,2x4,0x0",
        )

        profile = load_profile(bundle)

        assert [(r.left, r.front, r.right, r.back) for r in profile.bed.exclusions] == [
            (80, 0, 120, 10),
            (0, 0, 2, 4),
        ]

    def test_changes_identity_on_parent_edit(self, bundle):
        edit(bundle, "process", inherits="A")
        parent(bundle, 1, "A", wall_loops="3")
        original = load_profile(bundle)

        parent(bundle, 1, "A", wall_loops="4")
        current = load_profile(bundle)

        assert original.sha256 != current.sha256

    @pytest.mark.parametrize(
        ("kind", "fields", "message"),
        [
            ("filament", {"printhost_password": "private"}, "connection"),
            ("process", {"post_process": ["run-me"]}, "post_process"),
            ("machine", {"include": ["user"]}, "include"),
            ("process", {"process_change_extrusion_role_gcode": "G1"}, "G-code"),
            ("process", {"compatible_printers": ["Other"]}, "incompatible"),
            ("process", {"compatible_printers_condition": "1"}, "condition"),
            ("filament", {"compatible_prints": ["Other"]}, "incompatible"),
            ("filament", {"filament_type": ["ABS"]}, "filament"),
            ("filament", {"nozzle_temperature": ["255"]}, "temperature"),
            ("filament", {"filament_diameter": ["0"]}, "diameter"),
            ("machine", {"nozzle_diameter": ["0.4", "0.6"]}, "nozzle"),
            ("machine", {"printer_variant": "0.6"}, "nozzle"),
            (
                "machine",
                {"printable_area": ["0x0", "100x0", "100x50", "0x100"]},
                "rectangular",
            ),
            ("machine", {"printable_height": "NaN"}, "height"),
            ("machine", {"bed_exclude_area": ["0x0", "10x0", "0x10"]}, "rectangular"),
            ("machine", {"bed_exclude_volumes": "0..4;100x0,broken"}, "exclusion"),
            ("machine", {"max_layer_height": ["0.18"]}, "layer"),
            ("machine", {"type": "filament"}, "machine"),
            ("machine", {"name": "  "}, "name"),
            ("process", {"inherits": "A"}, "inherit"),
        ],
    )
    def test_rejects_untrusted_preset(self, bundle, kind, fields, message):
        edit(bundle, kind, **fields)

        with pytest.raises(ValueError, match=message):
            load_profile(bundle)

    def test_rejects_duplicate_setting(self, bundle):
        (bundle / "process.json").write_text(
            '{"post_process":["script"],"post_process":[]}'
        )

        with pytest.raises(ValueError, match="duplicate"):
            load_profile(bundle)

    def test_rejects_oversized_profile(self, bundle):
        (bundle / "machine.json").write_bytes(bytes(1024 * 1024 + 1))

        with pytest.raises(ValueError, match="size"):
            load_profile(bundle)

    @pytest.mark.parametrize(
        ("name", "inherits"), [("A", "Standard"), ("A", "A"), ("wrong", "")]
    )
    def test_rejects_broken_chain(self, bundle, name, inherits):
        edit(bundle, "process", inherits="A")
        parent(bundle, 1, name, inherits=inherits)

        with pytest.raises(ValueError, match="inherit"):
            load_profile(bundle)

    def test_rejects_script_in_shadowed_parent(self, bundle):
        edit(bundle, "process", inherits="A")
        parent(bundle, 1, "A", post_process=["bad"])

        with pytest.raises(ValueError, match="post_process"):
            load_profile(bundle)

    @pytest.mark.parametrize(
        ("kind", "setting"),
        [
            ("process", {"curr_bed_type": "Unknown"}),
            ("process", {"curr_bed_type": "Textured PEI Plate"}),
            ("filament", {"cool_plate_temp": ["0"]}),
            ("filament", {"cool_plate_temp_initial_layer": ["121"]}),
        ],
        ids=["unknown-bed", "missing-temperatures", "unavailable", "too-hot"],
    )
    def test_rejects_unavailable_build_surface(self, bundle, kind, setting):
        edit(bundle, kind, **setting)

        with pytest.raises(ValueError):
            load_profile(bundle)

    @pytest.mark.parametrize(
        "offset",
        [[], ["0x0", "0x0"], ["NaNx0"], ["0x200"], ["bad"]],
        ids=["missing", "multiple", "nan", "too-large", "malformed"],
    )
    def test_rejects_malformed_tool_offset(self, bundle, offset):
        edit(bundle, "machine", extruder_offset=offset)

        with pytest.raises(ValueError):
            load_profile(bundle)

    @pytest.mark.parametrize(
        "key",
        [
            "support_filament",
            "support_interface_filament",
            "sparse_infill_filament",
            "wall_filament",
            "solid_infill_filament",
            "wipe_tower_filament",
        ],
    )
    def test_rejects_extra_material_slots(self, bundle, key):
        edit(bundle, "process", **{key: "2"})

        with pytest.raises(ValueError, match="filament"):
            load_profile(bundle)
