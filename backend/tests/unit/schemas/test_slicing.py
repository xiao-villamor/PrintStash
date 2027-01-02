"""Only supported, bounded plate inputs may cross the process boundary."""

import json

import pytest
from pydantic import ValidationError

from app.schemas.slicing import (
    PlacementPair,
    PlateObject,
    PrintBed,
    SliceConfiguration,
    SliceInput,
    SlicePlan,
    SliceProfile,
    SliceSettings,
)
from tests.factories.slicing import PROFILE, slice_input, slice_plan


class TestPlacementPair:
    @pytest.mark.parametrize(
        ("prior", "current"), [(None, None), (None, 0), (17, None), (True, 1)]
    )
    def test_requires_an_identifiable_placement(self, prior, current):
        with pytest.raises(ValidationError):
            PlacementPair.model_validate({"previous_number": prior, "number": current})


class TestSliceSettings:
    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("post_process", "command"),
            ("start_gcode", "command"),
            ("layer_height", 0.001),
            ("wall_loops", True),
            ("wall_loops", 9),
            ("enable_support", 1),
            ("sparse_infill_density", 81),
            ("support_type", "unknown"),
            ("outer_wall_speed", -1),
            ("brim_width", float("inf")),
        ],
        ids=[
            "scripts",
            "custom-code",
            "height",
            "coercion",
            "walls",
            "boolean",
            "percent",
            "support",
            "speed",
            "infinite",
        ],
    )
    def test_refuses_unapproved_controls(self, name: str, value: object):
        settings = slice_input(1, 2, 3, "a" * 64).configuration.settings.model_dump()

        with pytest.raises(ValidationError):
            SliceSettings.model_validate({**settings, name: value})


class TestMaterialAssignment:
    def test_requires_a_feed_for_a_spool(self):
        config = slice_input(1, 2, 3, "a" * 64).configuration.model_dump()

        with pytest.raises(ValidationError, match="feed holding this spool"):
            SliceConfiguration.model_validate(
                {**config, "printer_id": 1, "spool_id": 7}
            )


class TestPrintBed:
    def test_accepts_the_offset_from_a_translated_machine(self):
        bed = PrintBed(width=250, depth=200, height=180, origin_x=-2100, origin_y=1750)

        assert (bed.origin_x, bed.origin_y) == (-2100, 1750)

    @pytest.mark.parametrize(
        ("change", "count"),
        [
            ({"left": 2}, 1),
            ({"back": -4}, 1),
            ({"right": float("inf")}, 1),
            ({"front": -4001}, 1),
            ({}, 49),
        ],
        ids=["flat", "inverted", "nonfinite", "outside-limit", "too-many"],
    )
    def test_rejects_malformed_exclusions(self, change, count):
        region = {"left": -2, "front": -3, "right": 2, "back": 3} | change

        with pytest.raises(ValidationError):
            PrintBed.model_validate(
                {**PROFILE.bed.model_dump(), "exclusions": [region] * count}
            )


class TestSliceProfile:
    def test_keeps_the_approved_multicolor_compatibility_digest(self):
        data = PROFILE.model_dump(mode="json")
        data.update(multicolor=True, palette_compatibility_sha256="b" * 64)

        profile = SliceProfile.model_validate(data)

        assert (
            profile.model_dump(mode="json")["palette_compatibility_sha256"] == "b" * 64
        )

    @pytest.mark.parametrize(
        ("multicolor", "value"),
        [(False, "a" * 64), (True, "B" * 64), (True, "g" * 64), (True, "a" * 63)],
    )
    def test_rejects_an_invalid_palette_fingerprint(self, multicolor, value):
        data = PROFILE.model_dump(mode="json")
        data.update(multicolor=multicolor, palette_compatibility_sha256=value)
        with pytest.raises(ValidationError):
            SliceProfile.model_validate(data)

    def test_reopens_a_profile_without_footprints(self):
        data = slice_plan(1, 2, 3, "a" * 64).model_dump(mode="json")
        profile = data["profile"]
        profile.pop("skirt_distance_mm", None)
        profile["bed"].pop("exclusions", None)

        saved = SlicePlan.model_validate(data)

        assert saved.profile.bed.exclusions == ()
        assert saved.profile.skirt_distance_mm is None

    def test_accepts_machine_limits(self):
        data = PROFILE.model_dump(mode="json")
        region = {"left": -128, "front": -128, "right": -110, "back": -100}
        data["bed"]["exclusions"] = [region] * 48
        data["skirt_distance_mm"] = 3.75

        profile = SliceProfile.model_validate(data)

        assert len(profile.bed.exclusions) == 48
        assert profile.bed.exclusions[0].model_dump() == region
        assert profile.skirt_distance_mm == 3.75

    @pytest.mark.parametrize("distance", [-1, 1000, float("nan"), True])
    def test_rejects_invalid_skirt_distance(self, distance):
        with pytest.raises(ValidationError):
            SliceProfile.model_validate(
                {**PROFILE.model_dump(), "skirt_distance_mm": distance}
            )


class TestPlateObject:
    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("source", -1),
            ("source", 16),
            ("x", float("nan")),
            ("scale", 0),
            ("ry", 36001),
            ("file", "../model.stl"),
        ],
        ids=["negative-source", "too-many", "not-finite", "zero", "angle", "filename"],
    )
    def test_rejects_malformed_transforms(self, name: str, value: object):
        pose = dict(source=0, x=0, y=0, rx=0, ry=0, rz=0, scale=100)

        with pytest.raises(ValidationError):
            PlateObject.model_validate({**pose, name: value})


def _project(active=(0,), sibling=(0,), extras=0):
    item = slice_input(1, 2, 3, "a" * 64).model_dump(mode="json")
    config = item["configuration"]
    pose = config["objects"][0]
    config["plate_number"] = 2
    config["objects"] = [{**pose, "source": i} for i in active]
    config["other_plates"] = [
        {
            "number": 1,
            "objects": [{**pose, "source": i} for i in sibling],
            "settings": {**config["settings"], "wall_loops": 6},
        }
    ]
    item["extras"] = [
        {
            "token": f"{i:032x}",
            "filename": f"extra-{i}.stl",
            "size_bytes": 684,
            "sha256": f"{i:064x}",
        }
        for i in range(1, extras + 1)
    ]
    return item


class TestSliceInput:
    def test_rejects_mismatched_selection_in_a_saved_plan(self):
        plan = slice_plan(1, 2, 3, "c" * 64).model_dump(mode="json")
        plan["engine"]["provider_sha256"] = "b" * 64
        plan["configuration"]["provider_sha256"] = "a" * 64

        with pytest.raises(ValidationError, match="Plan differs from selected engine"):
            SlicePlan.model_validate(plan)

    def test_reads_a_plan_from_before_selection_pinning(self):
        plan = slice_plan(1, 2, 3, "c" * 64).model_dump(mode="json")
        plan["engine"]["provider_sha256"] = "b" * 64
        assert "provider_sha256" not in plan["configuration"]

        assert SlicePlan.model_validate(plan).model_dump(mode="json") == plan

    def test_accepts_a_full_project_with_copies(self):
        project = _project(active=range(16), sibling=(0,) * 16, extras=15)
        config = project["configuration"]
        first = config["other_plates"][0]
        config["plate_number"] = 16
        config["other_plates"] = [{**first, "number": i} for i in range(1, 16)]

        request = SliceInput.model_validate(project)

        assert request.model_dump(mode="json") == project
        assert SliceInput.model_validate_json(request.model_dump_json()) == request

    @pytest.mark.parametrize(
        ("active", "numbers"),
        [
            (0, [1]),
            (17, [1]),
            (True, [2]),
            (2, [1.0]),
            (2, [0]),
            (2, [17]),
            (1, [1]),
            (3, [1, 1]),
            (1, list(range(1, 17))),
        ],
        ids=[
            "zero",
            "too-high",
            "boolean",
            "coerced",
            "sibling-zero",
            "sibling-high",
            "active-repeated",
            "sibling-repeated",
            "excess-layouts",
        ],
    )
    def test_rejects_invalid_plate_numbers(self, active, numbers):
        project = _project()
        config = project["configuration"]
        sibling = config["other_plates"][0]
        config["plate_number"] = active
        config["other_plates"] = [{**sibling, "number": i} for i in numbers]

        with pytest.raises(ValidationError):
            SliceInput.model_validate(project)

    @pytest.mark.parametrize(
        "change",
        ["empty", "overflow", "missing-settings", "script", "transform", "unknown"],
    )
    def test_refuses_untrusted_sibling_layouts(self, change):
        project = _project()
        sibling = project["configuration"]["other_plates"][0]
        sibling.update(
            {
                "empty": {"objects": []},
                "overflow": {"objects": sibling["objects"] * 17},
                "missing-settings": {"settings": None},
                "script": {"settings": {**sibling["settings"], "post_process": "run"}},
                "transform": {"objects": [{**sibling["objects"][0], "scale": 0}]},
                "unknown": {"engine_id": "untrusted"},
            }[change]
        )

        with pytest.raises(ValidationError):
            SliceInput.model_validate(project)

    @pytest.mark.parametrize(
        ("active", "sibling", "extras"),
        [
            ((1,), (0,), 1),
            ((0,), (1,), 1),
            ((0, 2), (0,), 2),
            ((0,), (0,), 1),
            ((0,), (0, 2), 1),
        ],
        ids=["active-artifact", "sibling-artifact", "gap", "unused", "unknown"],
    )
    def test_requires_exact_project_source_references(self, active, sibling, extras):
        with pytest.raises(ValidationError):
            SliceInput.model_validate(_project(active, sibling, extras))

    @pytest.mark.parametrize("failure", ["duplicate", "oversize"])
    def test_keeps_project_wide_source_limits(self, failure):
        project = _project((0, 1), (0, 2), 2)
        first, second = project["extras"]
        first["size_bytes"] = 50_000_043
        second.update(
            {
                "duplicate": {"token": first["token"]},
                "oversize": {"size_bytes": 50_000_042},
            }[failure]
        )

        with pytest.raises(ValidationError):
            SliceInput.model_validate(project)

    def test_requires_the_library_source_on_the_plate(self):
        item = slice_input(1, 2, 3, "a" * 64)
        pose = item.configuration.objects[0].model_copy(update={"source": 1})
        draft = item.configuration.model_copy(update={"objects": (pose,)})

        with pytest.raises(ValidationError):
            type(item).model_validate({**item.model_dump(), "configuration": draft})


def _palette():
    return [
        {"profile_id": PROFILE.id, "profile_sha256": PROFILE.sha256, "color": color}
        for color in ("#2277BA", "#F65107", "#48BB78", "#123456")
    ]


_BOX = {
    "kind": "modifier",
    "x": -2,
    "y": 2,
    "z": 10,
    "height": 20,
    "width": 15,
    "depth": 10,
    "overrides": {"sparse_infill_density": 45},
}


class TestObjectOptions:
    def test_roundtrips_painted_layout(self):
        project = _project()
        config = project["configuration"]
        config["filaments"] = _palette()
        config["settings"]["enable_support"] = True
        config["objects"][0].update(
            filament=2,
            overrides={"wall_loops": 6, "sparse_infill_pattern": "gyroid"},
            colors=[{"first": 0, "last": 0, "filament": 4}],
            supports=[{"first": 1, "last": 2, "mode": "enforce"}],
            modifiers=[_BOX],
        )

        request = SliceInput.model_validate_json(json.dumps(project))

        assert request.model_dump(mode="json") == project

    def test_excludes_optional_defaults_from_legacy_plates(self):
        request = slice_input(1, 2, 3, "a" * 64).model_dump(mode="json")

        assert "project" not in request
        assert "filaments" not in request["configuration"]
        assert set(request["configuration"]["objects"][0]) == {
            "x",
            "y",
            "rx",
            "ry",
            "rz",
            "scale",
            "source",
        }

    @pytest.mark.parametrize(
        "change",
        [
            {"overrides": {"post_process": "run"}},
            {"overrides": {"wall_loops": True}},
            {"overrides": {"sparse_infill_density": 81}},
            {"overrides": {"layer_height": 0.16}},
            {"overrides": {"inner_wall_speed": None}},
            {"overrides": {}},
            {"colors": [{"first": 11, "last": 2, "filament": 1}]},
            {"colors": [{"first": 0, "last": 1, "filament": 5}]},
            {"colors": [{"first": 0, "last": 1, "filament": 1}] * 2},
            {"supports": [{"first": -1, "last": 0, "mode": "block"}]},
            {"supports": [{"first": 1, "last": 2_000_000, "mode": "block"}]},
            {"supports": [{"first": 1, "last": 1, "mode": "erase"}]},
            {
                "supports": [
                    {"first": 10, "last": 12, "mode": "block"},
                    {"first": 0, "last": 0, "mode": "enforce"},
                ]
            },
            {"supports": [{"first": 0, "last": 0, "mode": "block"}] * 4097},
            {"modifiers": [_BOX] * 9},
            {"modifiers": [{**_BOX, "z": 9.99}]},
            {"modifiers": [{**_BOX, "width": 0}]},
            {"modifiers": [{**_BOX, "kind": "support_blocker"}]},
            {"modifiers": [{k: v for k, v in _BOX.items() if k != "overrides"}]},
            {"filament": False},
            {"filament": 0},
        ],
        ids=[
            "script",
            "boolean",
            "density",
            "height",
            "unset",
            "empty",
            "reversed",
            "slot",
            "overlap",
            "negative",
            "triangle",
            "mode",
            "sort",
            "ranges",
            "boxes",
            "below",
            "flat",
            "wrong-kind",
            "modifier",
            "bool",
            "zero",
        ],
    )
    def test_rejects_malformed_object_edit(self, change):
        pose = _project()["configuration"]["objects"][0]

        with pytest.raises(ValidationError):
            PlateObject.model_validate({**pose, **change})

    @pytest.mark.parametrize(
        "alteration",
        [
            {"profile_sha256": "e" * 64},
            {"color": "#aabbcc"},
            {"color": "#FFEE0000"},
            {"profile_id": ""},
            {"profile_id": "different"},
            {"script": "run"},
            None,
        ],
        ids=["sha", "case", "alpha", "empty", "profile", "script", "five"],
    )
    def test_requires_valid_palette(self, alteration):
        project = _project()
        palette = _palette()
        if alteration is not None:
            palette[0].update(alteration)
        else:
            palette.append(palette[0])
        project["configuration"]["filaments"] = palette

        with pytest.raises(ValidationError):
            SliceInput.model_validate(project)

    @pytest.mark.parametrize(
        "change",
        [
            {"filament": 2},
            {"colors": [{"first": 0, "last": 1, "filament": 2}]},
            {"supports": [{"first": 0, "last": 1, "mode": "enforce"}]},
            {
                "modifiers": [
                    {
                        "kind": "support_blocker",
                        **{
                            k: v
                            for k, v in _BOX.items()
                            if k not in ("kind", "overrides")
                        },
                    }
                ]
            },
        ],
        ids=["unknown", "paint", "support", "support-box"],
    )
    def test_checks_inactive_plate_assignments(self, change):
        project = _project()
        second = project["configuration"]["other_plates"][0]
        second["settings"]["enable_support"] = False
        second["objects"][0].update(change)

        with pytest.raises(ValidationError):
            SliceInput.model_validate(project)

    def test_bounds_combined_paint_payload(self):
        project = _project()
        config = project["configuration"]
        ranges = [{"first": i, "last": i, "filament": 1} for i in range(4096)]
        first = config["other_plates"][0]
        first["objects"] = [{**first["objects"][0], "colors": ranges}] * 2
        config["other_plates"] = [{**first, "number": i} for i in range(3, 17)]

        with pytest.raises(ValidationError, match="paint budget"):
            SliceInput.model_validate(project)


def _imported():
    return {
        "format": "3mf",
        "manifest_sha256": "a" * 64,
        "parts": ["b" * 64, "c" * 64],
        "acknowledged": True,
    }


class TestImportedSource:
    def test_accepts_separate_parts_on_different_plates(self):
        project = {**_project(active=(1,)), "project": _imported()}

        assert SliceInput.model_validate(project).model_dump(mode="json") == project

    @pytest.mark.parametrize(
        "issue", ["extras", "fingerprint", "empty", "excess", "unknown", "ack"]
    )
    def test_rejects_unbound_project_parts(self, issue):
        project = _project(
            active=(2,) if issue == "unknown" else (0,), extras=int(issue == "extras")
        )
        project["project"] = {
            **_imported(),
            **{
                "extras": {},
                "fingerprint": {"manifest_sha256": "hello"},
                "empty": {"parts": []},
                "excess": {"parts": ["f" * 64] * 17},
                "unknown": {},
                "ack": {"acknowledged": "yes"},
            }[issue],
        }

        with pytest.raises(ValidationError):
            SliceInput.model_validate(project)

    def test_rejects_unknown_file_formats(self):
        project = {**_project(), "project": {**_imported(), "format": "gcode"}}

        with pytest.raises(ValidationError):
            SliceInput.model_validate(project)


class TestSlotSupply:
    @pytest.mark.parametrize(
        ("index", "printer", "supply"),
        [
            (0, 3, {"filament_profile_id": 1}),
            (1, 3, {"feed_id": "manual:A1", "spool_id": 5}),
            (1, 3, {"feed_id": "manual:A2", "spool_id": 7}),
            (1, 3, {"feed_id": "manual:A2", "filament_profile_id": 4}),
            (1, None, {"feed_id": "manual:A2", "spool_id": 4}),
        ],
        ids=["duplicate-primary", "same-feed", "same-spool", "ambiguous", "no-printer"],
    )
    def test_rejects_ambiguous_supply(self, index, printer, supply):
        project = _project()
        config = project["configuration"]
        config["filaments"] = _palette()
        config["filaments"][index]["supply"] = supply
        if printer:
            config.update(printer_id=printer, feed_id="manual:A1", spool_id=7)

        with pytest.raises(ValidationError):
            SliceInput.model_validate(project)


class TestExpert:
    def test_records_separate_support_materials(self):
        item = _project()
        config = item["configuration"]
        config["filaments"] = _palette()[:2]
        edits = {"support_filament": 1, "support_interface_filament": 2}
        config["settings"].update(enable_support=True, expert=edits)
        checked = SliceInput.model_validate(item)
        assert checked.configuration.settings.expert == edits

    @pytest.mark.parametrize(
        ("enabled", "choice"),
        [(False, 1), (True, 2), (True, 1.5), (True, -1), (True, True), (True, 5)],
    )
    def test_requires_assigned_support_materials_on_each_plate(self, enabled, choice):
        item = _project()
        config = item["configuration"]
        config["other_plates"][0]["settings"].update(
            enable_support=enabled, expert={"support_interface_filament": choice}
        )
        with pytest.raises(ValidationError):
            SliceInput.model_validate(item)

    def test_keeps_automatic_support_materials_without_a_palette(self):
        item = _project()
        config = item["configuration"]
        config["settings"].update(enable_support=False, expert={"support_filament": 0})
        assert SliceInput.model_validate(item).configuration.settings.expert == {
            "support_filament": 0
        }

    def test_accepts_a_sparse_expert_override(self):
        settings = PROFILE.defaults.model_dump(mode="json")
        edits = {
            "initial_layer_print_height": 0.21,
            "top_surface_pattern": "monotonic",
            "overhang_fan_speed": 72,
            "inner_wall_acceleration": 0,
            "support_on_build_plate_only": False,
        }

        saved = SliceSettings.model_validate({**settings, "expert": edits})

        assert saved.model_dump(mode="json") == {**settings, "expert": edits}
        assert "expert" not in settings

    @pytest.mark.parametrize(
        "edits",
        [
            {"post_process": "run"},
            {"machine_start_gcode": "G1"},
            {"inner_wall_acceleration": 42},
            {"outer_wall_acceleration": 0},
            {"initial_layer_acceleration": 21000},
            {"ironing_flow": True},
            {"ironing_spacing": 0.001},
            {"top_surface_speed": 401},
            {"support_interface_top_layers": 11},
            {"ironing_type": "unknown"},
            {"bottom_surface_pattern": "unsafe"},
            {"fan_min_speed": 80, "fan_max_speed": 40},
            {"close_fan_the_first_x_layers": 51},
            {"support_top_z_distance": float("inf")},
            {"initial_layer_print_height": 0.181},
            {"support_on_build_plate_only": 1},
            {"support_speed": "120"},
        ],
        ids=[
            "script",
            "gcode",
            "accel",
            "zero",
            "max",
            "bool",
            "spacing",
            "speed",
            "layers",
            "ironing",
            "surface",
            "fan-order",
            "cooling",
            "finite",
            "precision",
            "flag",
            "coercion",
        ],
    )
    def test_blocks_unsafe_expert_values(self, edits):
        with pytest.raises(ValidationError):
            SliceSettings.model_validate(
                {**PROFILE.defaults.model_dump(), "expert": edits}
            )

    @pytest.mark.parametrize(
        "fields",
        [
            {"initial_layer_height_range_mm": [0.24, 0.12]},
            {"max_acceleration_mm_s2": 0},
            {
                "expert_defaults": {"default_acceleration": 8000},
                "max_acceleration_mm_s2": 5000,
            },
            {"expert_defaults": {"fan_min_speed": 56, "fan_max_speed": 40}},
            {
                "expert_defaults": {"initial_layer_print_height": 0.3},
                "initial_layer_height_range_mm": [0.12, 0.24],
            },
        ],
        ids=["reversed", "limit", "acceleration", "fan", "height"],
    )
    def test_refuses_unsafe_expert_defaults(self, fields):
        with pytest.raises(ValidationError):
            SliceProfile.model_validate({**PROFILE.model_dump(), **fields})
