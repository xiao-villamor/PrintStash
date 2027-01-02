"""Optional expert controls must match their approved preset and effective output."""

import hashlib
import json
import re

import pytest

from orca_engine import profiles
from orca_engine.errors import Code, Refusal
from orca_engine.output import _snapshot
from orca_engine.palette import resolve_palette
from orca_engine.profiles import load_profile

DEFAULTS = {
    "initial_layer_print_height": 0.2,
    "initial_layer_infill_speed": 100,
    "initial_layer_acceleration": 500,
    "default_acceleration": 10000,
    "outer_wall_acceleration": 5000,
    "inner_wall_acceleration": 0,
    "top_shell_thickness": 1.0,
    "bottom_shell_thickness": 0,
    "top_surface_pattern": "monotonicline",
    "bottom_surface_pattern": "monotonic",
    "top_surface_speed": 180,
    "support_on_build_plate_only": False,
    "support_top_z_distance": 0.2,
    "support_bottom_z_distance": 0.2,
    "support_object_xy_distance": 0.35,
    "support_interface_top_layers": 2,
    "support_interface_bottom_layers": 2,
    "support_speed": 150,
    "support_interface_speed": 80,
    "ironing_type": "no ironing",
    "ironing_flow": 10,
    "ironing_spacing": 0.15,
    "ironing_speed": 30,
    "close_fan_the_first_x_layers": 1,
    "fan_min_speed": 40,
    "fan_max_speed": 100,
    "overhang_fan_speed": 80,
}
EDITS = {
    "initial_layer_print_height": 0.24,
    "initial_layer_infill_speed": 90,
    "initial_layer_acceleration": 800,
    "default_acceleration": 11000,
    "outer_wall_acceleration": 4000,
    "inner_wall_acceleration": 9000,
    "top_shell_thickness": 1.2,
    "bottom_shell_thickness": 0.8,
    "top_surface_pattern": "concentric",
    "bottom_surface_pattern": "rectilinear",
    "top_surface_speed": 110,
    "support_on_build_plate_only": True,
    "support_top_z_distance": 0.25,
    "support_bottom_z_distance": 0.15,
    "support_object_xy_distance": 0.4,
    "support_interface_top_layers": 4,
    "support_interface_bottom_layers": 1,
    "support_speed": 135,
    "support_interface_speed": 60,
    "ironing_type": "top",
    "ironing_flow": 12,
    "ironing_spacing": 0.18,
    "ironing_speed": 45,
    "close_fan_the_first_x_layers": 3,
    "fan_min_speed": 60,
    "fan_max_speed": 90,
    "overhang_fan_speed": 70,
}


def update(bundle, kind, **changes):
    path = bundle / f"{kind}.json"
    path.write_text(json.dumps(json.loads(path.read_bytes()) | changes))


@pytest.fixture
def expert_bundle(bundle):
    update(
        bundle,
        "machine",
        machine_max_acceleration_extruding=["15000", "10000"],
        machine_max_acceleration_x=["13000", "9000"],
        machine_max_acceleration_y=["12000", "8000"],
    )
    update(
        bundle,
        "process",
        initial_layer_infill_speed=["100", "100"],
        initial_layer_acceleration=["500", "500"],
        default_acceleration=["10000", "10000"],
        outer_wall_acceleration=["5000", "5000"],
        inner_wall_acceleration=["0", "0"],
        top_shell_thickness="1",
        bottom_shell_thickness="0",
        top_surface_pattern="monotonicline",
        bottom_surface_pattern="monotonic",
        top_surface_speed=["180", "180"],
        support_on_build_plate_only="0",
        support_top_z_distance="0.2",
        support_bottom_z_distance="0.2",
        support_object_xy_distance="0.35",
        support_interface_top_layers="2",
        support_interface_bottom_layers="2",
        support_speed=["150", "150"],
        support_interface_speed=["80", "80"],
        ironing_type="no ironing",
        ironing_flow="10%",
        ironing_spacing="0.15",
        ironing_speed="30",
    )
    update(
        bundle,
        "filament",
        close_fan_the_first_x_layers=["1"],
        fan_min_speed=["40"],
        fan_max_speed=["100"],
        overhang_fan_speed=["80"],
    )
    return bundle


class TestExpertControls:
    def test_exposes_only_usable_expert_defaults(self, expert_bundle):
        catalog = load_profile(expert_bundle).describe("desk")

        assert catalog["expert_defaults"] == DEFAULTS
        assert catalog["initial_layer_height_range_mm"] == [0.08, 0.28]
        assert catalog["max_acceleration_mm_s2"] == 12000
        assert "expert" not in catalog["defaults"]

    def test_omits_unusable_expert_controls(self, expert_bundle):
        update(expert_bundle, "machine", machine_max_acceleration_y=[])
        update(
            expert_bundle,
            "process",
            ironing_type="future",
            top_surface_speed=["100", "210"],
            ironing_spacing="500%",
            top_shell_thickness="nil",
        )
        update(expert_bundle, "filament", fan_min_speed=["105"])

        profile = load_profile(expert_bundle)
        catalog = profile.describe("desk")

        assert "max_acceleration_mm_s2" not in catalog
        assert not {
            "fan_min_speed",
            "fan_max_speed",
            "ironing_spacing",
            "ironing_type",
            "top_surface_speed",
            "default_acceleration",
            "top_shell_thickness",
        }.intersection(catalog["expert_defaults"])
        assert profile.apply({"wall_loops": 5}).process["wall_loops"] == "5"

    def test_applies_pinned_expert_values(self, expert_bundle):
        profile = load_profile(expert_bundle)

        applied = profile.apply({"expert": EDITS, "wall_loops": 3})

        assert applied.sha256 == profile.sha256
        assert applied.process["wall_loops"] == "3"
        assert applied.process["ironing_flow"] == "12%"
        assert applied.process["support_on_build_plate_only"] == "1"
        assert applied.process["default_acceleration"] == ["11000", "11000"]
        assert applied.filament["fan_min_speed"] == ["60"]
        assert applied.describe("desk")["expert_defaults"] == EDITS
        assert profile.describe("desk")["expert_defaults"] == DEFAULTS
        assert profile.apply({}) == profile.apply({"expert": {}})

    @pytest.mark.parametrize(
        "edits",
        [
            None,
            [],
            True,
            {"post_process": "script"},
            {"filament_start_gcode": ["G28"]},
            {"initial_layer_print_height": 0.29},
            {"initial_layer_print_height": 0.07},
            {"initial_layer_print_height": "0.20"},
            {"ironing_spacing": 0.123},
            {"initial_layer_infill_speed": True},
            {"ironing_flow": 101},
            {"support_on_build_plate_only": 1},
            {"support_interface_top_layers": 11},
            {"outer_wall_acceleration": 0},
            {"inner_wall_acceleration": 99},
            {"default_acceleration": 12001},
            {"fan_max_speed": 39},
            {"fan_min_speed": 85, "fan_max_speed": 80},
            {"ironing_type": "unsupported"},
            {"top_surface_pattern": "not-a-pattern"},
            {"top_surface_speed": 0},
            {"bottom_shell_thickness": float("inf")},
            {"ironing_speed": "30"},
            {"overhang_fan_speed": 101},
            {"fan_min_speed": -1},
            {"support_top_z_distance": False},
            {"support_object_xy_distance": 5.01},
        ],
        ids=[
            "null",
            "list",
            "bool",
            "script",
            "startup",
            "above",
            "below",
            "cast",
            "precision",
            "bool-speed",
            "flow",
            "support-flag",
            "interfaces",
            "outer",
            "inner",
            "machine",
            "fan",
            "fan-pair",
            "ironing",
            "surface",
            "speed",
            "nonfinite",
            "iron-speed",
            "overhang",
            "negative",
            "distance-type",
            "distance-limit",
        ],
    )
    def test_refuses_invalid_expert_settings(self, expert_bundle, edits):
        with pytest.raises(ValueError):
            load_profile(expert_bundle).apply({"expert": edits})

    @pytest.mark.parametrize(
        "change",
        [
            {"ironing_flow": "11%"},
            {"support_on_build_plate_only": "0"},
            {"fan_min_speed": ["80"]},
            {"fan_max_speed": []},
            {"top_surface_speed": ["110", "45"]},
            {"outer_wall_acceleration": ["3500", "4000"]},
        ],
        ids=["flow", "supports", "fan", "empty", "speed", "acceleration"],
    )
    def test_rejects_lost_expert_values(self, expert_bundle, change):
        profile = load_profile(expert_bundle).apply({"expert": EDITS})
        effective = (
            profile.process
            | profile.machine
            | profile.filament
            | {
                "printer_settings_id": "Printer",
                "print_settings_id": "Standard",
                "filament_settings_id": ["PLA"],
                "curr_bed_type": "Cool Plate",
            }
        )
        assert json.loads(_snapshot(effective, profile))["filament"][
            "fan_min_speed"
        ] == ["60"]

        with pytest.raises(ValueError):
            _snapshot(effective | change, profile)


_SUPPORT = {"support_filament": 0, "support_interface_filament": 0}


@pytest.fixture
def colored(expert_bundle, monkeypatch):
    update(
        expert_bundle,
        "machine",
        printer_model="Bambu Lab X1 Carbon",
        single_extruder_multi_material="1",
        printable_area=["0x0", "256x0", "256x256", "0x256"],
        extruder_offset=["0x2"],
        printable_height="250",
        nozzle_volume=["107", "107"],
        retract_length_toolchange=["2", "2"],
        change_filament_gcode="synthetic test marker",
    )
    update(
        expert_bundle,
        "filament",
        nozzle_temperature=["220"],
        nozzle_temperature_range_high=["240"],
        filament_max_volumetric_speed=["21"],
        filament_long_retractions_when_cut=["1", "1"],
        filament_retraction_distances_when_cut=["18", "18"],
    )
    update(
        expert_bundle, "process", support_filament="0", support_interface_filament="0"
    )
    monkeypatch.setitem(
        profiles._CHANGE_TEMPLATES,
        "0.4",
        hashlib.sha256(b"synthetic test marker").hexdigest(),
    )
    return expert_bundle


class TestSupportFilaments:
    @pytest.mark.parametrize("case", ["verified", "change", "missing", "implicit"])
    def test_offers_automatic_support_slots_only_on_qualified_profiles(
        self, colored, case
    ):
        if case == "change":
            update(colored, "machine", change_filament_gcode="different")
        elif case == "missing":
            path = colored / "process.json"
            process = json.loads(path.read_bytes())
            del process["support_interface_filament"]
            path.write_text(json.dumps(process))
        elif case == "implicit":
            update(colored, "process", support_filament="1")
        record = load_profile(colored).describe("desk")
        assert bool(record.get("multicolor")) == (case != "change")
        expected = DEFAULTS | _SUPPORT if case == "verified" else DEFAULTS
        assert record["expert_defaults"] == expected

    @pytest.mark.parametrize("key", list(_SUPPORT))
    @pytest.mark.parametrize("number", [0, 1, 2, 4])
    def test_applies_explicit_support_slots(self, colored, key, number):
        profile = load_profile(colored)
        applied = profile.apply(
            {"enable_support": number > 0, "expert": {key: number}},
            slots=max(1, number),
        )
        assert applied.process[key] == str(number)
        assert profile.process[key] == "0"
        assert profile.sha256 == applied.sha256

    @pytest.mark.parametrize("key", list(_SUPPORT))
    @pytest.mark.parametrize(
        "case,value",
        [
            ("unverified", 0),
            ("missing", 1),
            ("disabled", 1),
            ("overflow", 3),
            ("negative", -1),
            ("maximum", 5),
            ("float", 1.0),
            ("boolean", False),
            ("text", "1"),
        ],
    )
    def test_rejects_unavailable_support_slots(self, colored, key, case, value):
        if case == "unverified":
            update(colored, "machine", change_filament_gcode="different")
        if case == "missing":
            update(colored, "process", support_interface_filament="1")
        profile = load_profile(colored)
        with pytest.raises(ValueError):
            profile.apply(
                {"enable_support": case != "disabled", "expert": {key: value}}, slots=2
            )

    @pytest.mark.parametrize("key", list(_SUPPORT))
    @pytest.mark.parametrize(
        "changed", ["0", "2", None, ["1"]], ids=["auto", "wrong", "missing", "vector"]
    )
    def test_checks_effective_support_selectors(self, colored, key, changed):
        profile = load_profile(colored).apply(
            {"enable_support": True, "expert": {key: 1}}
        )
        effective = (
            profile.process
            | profile.machine
            | profile.filament
            | {
                "printer_settings_id": "Printer",
                "print_settings_id": "Standard",
                "filament_settings_id": ["PLA"],
                "curr_bed_type": "Cool Plate",
            }
        )
        assert json.loads(_snapshot(effective, profile))["process"][key] == "1"
        with pytest.raises(ValueError):
            _snapshot(effective | {key: changed}, profile)


def _pair(primary, other, **claims):
    slots = [
        {"profile_id": "first", "profile_sha256": primary.sha256, "color": "#223344"},
        {
            "profile_id": "next",
            "profile_sha256": other.sha256,
            "color": "#CCEEFF",
            **claims,
        },
    ]
    return resolve_palette(slots, "first", primary, lambda _: other)


class TestPaletteFingerprint:
    def test_advertises_opaque_palette_identity(self, colored):
        update(colored, "filament", filament_start_gcode=["private test template"])
        approved = load_profile(colored)
        record = approved.describe("first")

        assert record["multicolor"] is True
        assert record["sha256"] == approved.sha256
        digest = record["palette_compatibility_sha256"]
        assert re.fullmatch(r"[a-f0-9]{64}", digest)
        assert digest != record["sha256"]
        assert approved.describe("next")["palette_compatibility_sha256"] == digest
        assert "synthetic test marker" not in json.dumps(record)
        assert "private test template" not in json.dumps(record)

    def test_omits_identity_for_unqualified_machines(self, colored):
        update(colored, "machine", change_filament_gcode="unverified")
        record = load_profile(colored).describe("first")

        assert "multicolor" not in record
        assert "palette_compatibility_sha256" not in record

    def test_shares_identity_after_equivalent_inheritance(self, colored):
        primary = load_profile(colored)
        process = colored / "process.json"
        settings = json.loads(process.read_bytes())
        base = {
            "type": "process",
            "name": "Base",
            "wall_loops": settings.pop("wall_loops"),
        }
        (colored / "parents").mkdir()
        (colored / "parents/process-1.json").write_text(json.dumps(base))
        process.write_text(
            json.dumps({**settings, "inherits": "Base"}, sort_keys=True, indent=4)
        )
        other = load_profile(colored)

        assert primary.sha256 != other.sha256
        assert len(_pair(primary, other)) == 2
        assert (
            primary.describe("first")["palette_compatibility_sha256"]
            == other.describe("next")["palette_compatibility_sha256"]
        )

    def test_keeps_interchangeable_filament_profiles_together(self, colored):
        primary = load_profile(colored)
        update(
            colored,
            "filament",
            name="Another reel",
            default_filament_colour=["#CCEEFF"],
            filament_cost=["11.25"],
            textured_plate_temp=["55"],
            textured_plate_temp_initial_layer=["60"],
        )
        other = load_profile(colored)

        assert primary.sha256 != other.sha256
        assert [slot.profile_id for slot in _pair(primary, other)] == ["first", "next"]
        assert (
            primary.describe("first")["palette_compatibility_sha256"]
            == other.describe("next")["palette_compatibility_sha256"]
        )

    @pytest.mark.parametrize(
        ("kind", "fields"),
        [
            ("machine", {"machine_max_acceleration_x": ["13000", "8900"]}),
            ("process", {"wall_loops": "4"}),
            ("process", {"curr_bed_type": "Textured PEI Plate"}),
            (
                "filament",
                {
                    "filament_type": ["PETG"],
                    "nozzle_temperature": ["255"],
                    "nozzle_temperature_range_high": ["270"],
                    "filament_max_volumetric_speed": ["15"],
                },
            ),
            ("filament", {"filament_diameter": ["1.750"]}),
            ("filament", {"nozzle_temperature": ["220", "219"]}),
            ("filament", {"nozzle_temperature_initial_layer": ["219"]}),
            ("filament", {"cool_plate_temp": ["36"]}),
            ("filament", {"cool_plate_temp_initial_layer": ["36"]}),
            ("filament", {"textured_plate_temp": ["36"]}),
            ("filament", {"textured_plate_temp_initial_layer": ["36"]}),
            ("filament", {"filament_start_gcode": ["different start"]}),
            ("filament", {"filament_end_gcode": ["different end"]}),
            ("filament", {"filament_retraction_length": ["0.8"]}),
            ("filament", {"filament_retract_length_toolchange": ["1.8"]}),
            ("filament", {"filament_retract_restart_extra_toolchange": ["0.1"]}),
        ],
        ids=[
            "machine",
            "process",
            "surface",
            "material",
            "diameter",
            "nozzle",
            "nozzle-initial",
            "cool",
            "cool-initial",
            "textured",
            "textured-initial",
            "start",
            "end",
            "retraction",
            "change",
            "restart",
        ],
    )
    def test_distinguishes_incompatible_profiles_with_identical_labels(
        self, colored, kind, fields
    ):
        update(
            colored,
            "filament",
            textured_plate_temp=["35"],
            textured_plate_temp_initial_layer=["35"],
        )
        surface = (
            "Textured PEI Plate"
            if any(k.startswith("textured_plate_temp") for k in fields)
            else "Cool Plate"
        )
        update(colored, "process", curr_bed_type=surface)
        primary = load_profile(colored)
        update(colored, kind, **fields)
        other = load_profile(colored)

        left, right = primary.describe("first"), other.describe("next")
        assert left["multicolor"] and right["multicolor"]
        for key in ("machine", "process", "filament"):
            assert left[key] == right[key]
        with pytest.raises(Refusal, match="matching machine") as error:
            _pair(primary, other)
        assert error.value.code == Code.INCOMPATIBLE
        assert (
            left["palette_compatibility_sha256"]
            != right["palette_compatibility_sha256"]
        )

    def test_rejects_client_asserted_compatibility(self, colored):
        primary = load_profile(colored)
        with pytest.raises(Refusal, match="approved profile") as error:
            _pair(primary, primary, palette_compatibility_sha256="b" * 64)
        assert error.value.code == Code.INCOMPATIBLE
