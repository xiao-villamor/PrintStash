"""Only supported, bounded plate inputs may cross the process boundary."""

import pytest
from pydantic import ValidationError

from app.schemas.slicing import (
    PlateObject,
    PrintBed,
    SliceConfiguration,
    SliceInput,
    SlicePlan,
    SliceProfile,
    SliceSettings,
)
from tests.factories.slicing import PROFILE, slice_input, slice_plan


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
