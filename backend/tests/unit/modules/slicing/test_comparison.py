"""A G-code comparison describes the selected plate while retaining both projects."""

from app.core.time import utcnow
from app.db.models.types import SliceStage
from app.modules.slicing import comparison
from app.schemas.slicing import SliceCost, SlicePlan, SliceResult, SliceStatus
from tests.factories.slicing import slice_plan


def _snapshot(
    *,
    source_id=3,
    digests="abc",
    active=(0, 1, 2),
    passive=3,
    walls=4,
):
    data = slice_plan(1, 2, source_id, "0" * 64).model_dump(mode="json")
    data["extras"] = [
        {
            "token": f"{number:032x}",
            "filename": f"part-{number}.stl",
            "size_bytes": 684,
            "sha256": digest * 64,
        }
        for number, digest in enumerate(digests, 1)
    ]
    config = data["configuration"]
    pose = config["objects"][0]
    config["objects"] = [
        {**pose, "source": source, "x": index * 10}
        for index, source in enumerate(active)
    ]
    config["other_plates"] = [
        {
            "number": 2,
            "settings": {**config["settings"], "wall_loops": walls},
            "objects": [pose, {**pose, "source": passive, "x": walls * 10}],
        }
    ]
    return SliceStatus(
        id="preview",
        model_id=1,
        design_version_id=2,
        source_file_id=source_id,
        created_at=utcnow(),
        stage=SliceStage.COMPLETED,
        error=None,
        job_id="job",
        revision_file_id=None,
        plan=SlicePlan.model_validate(data),
        result=SliceResult(
            sha256="d" * 64,
            seconds=60,
            grams=2,
            layers=4,
            filament_cost=0.1,
            cost=SliceCost(
                currency="USD",
                material=None,
                electricity=None,
                energy_kwh=None,
                total=None,
            ),
            warnings=(),
        ),
    )


def _object_change(base, *, plate=1, **edits):
    data = base.plan.model_dump(mode="json")
    config = data["configuration"]
    data["additional_materials"] = [{"feed": None, "filament": None}]
    config["settings"]["enable_support"] = True
    config["filaments"] = [
        {
            "profile_id": base.plan.profile.id,
            "profile_sha256": base.plan.profile.sha256,
            "color": color,
        }
        for color in ("#11AA33", "#FFDD00")
    ]
    layout = config if plate == 1 else config["other_plates"][0]
    layout["objects"][1].update(edits)
    return base.model_copy(update={"plan": SlicePlan.model_validate(data)})


def _reordered(base, indices, *, walls=None):
    data = base.plan.model_dump(mode="json")
    config = data["configuration"]
    objects = config["objects"]
    config["objects"] = [objects[i] for i in indices]
    config["other_plates"][0]["objects"].extend(
        obj for i, obj in enumerate(objects) if i not in indices
    )
    if walls is not None:
        config["objects"][-1]["overrides"] = {"wall_loops": walls}
    return base.model_copy(update={"plan": SlicePlan.model_validate(data)})


def _with_palette_digest(base, digest):
    data = base.plan.model_dump(mode="json")
    data["profile"]["multicolor"] = True
    if digest is not None:
        data["profile"]["palette_compatibility_sha256"] = digest
    return base.model_copy(update={"plan": SlicePlan.model_validate(data)})


class TestCompare:
    def test_aligns_positions_for_unchanged_survivors(self):
        left = _snapshot()
        right = _reordered(left, (0, 2))

        result = comparison.compare(left, right)

        assert not result.changed_objects
        assert [
            (row.previous_number, row.number) for row in result.placement_pairs
        ] == [(1, 1), (3, 2), (2, None)]

    def test_separates_an_unrelated_placement_at_the_same_position(self):
        result = comparison.compare(_snapshot(), _snapshot(digests="dbc"))

        assert [
            (row.previous_number, row.number) for row in result.placement_pairs
        ] == [(1, 1), (None, 2), (3, 3), (2, None)]

    def test_ignores_new_palette_metadata_on_an_unchanged_historical_profile(self):
        earlier = _with_palette_digest(_snapshot(), None)
        current = _with_palette_digest(earlier, "a" * 64)

        assert not comparison.compare(earlier, current).profile_changed
        assert not comparison.compare(current, earlier).profile_changed

    def test_reports_conflicting_palette_digests(self):
        earlier = _with_palette_digest(_snapshot(), "a" * 64)
        current = _with_palette_digest(earlier, "b" * 64)

        assert comparison.compare(earlier, current).profile_changed

    def test_tracks_the_survivor_after_removing_an_earlier_part(self):
        left = _reordered(_snapshot(), (0, 1, 2), walls=2)
        right = _reordered(left, (0, 2), walls=5)

        result = comparison.compare(left, right)

        assert result.source_changed
        assert result.placement_changed
        assert [
            change.model_dump(mode="json") for change in result.changed_objects
        ] == [{"number": 2, "previous_number": 3, "fields": ["wall_loops"]}]

    def test_prefers_the_matching_copy_at_its_original_position(self):
        left = _object_change(
            _snapshot(active=(0, 1, 1, 2)), overrides={"wall_loops": 6}
        )
        right = _reordered(left, (0, 2, 3))

        result = comparison.compare(left, right)

        assert result.placement_changed
        assert not result.source_changed
        assert not result.changed_objects

    def test_ignores_pure_list_reordering(self):
        left = _object_change(_snapshot(), overrides={"wall_loops": 7})
        right = _reordered(left, (0, 2, 1))

        result = comparison.compare(left, right)

        assert not result.placement_changed
        assert not result.source_changed
        assert not result.changed_objects

    def test_skips_unrelated_replacement_settings(self):
        left = _object_change(_snapshot(), overrides={"wall_loops": 2})
        right = _object_change(_snapshot(digests="dbc"), overrides={"wall_loops": 6})

        result = comparison.compare(left, right)

        assert result.placement_changed
        assert result.source_changed
        assert not result.changed_objects

    def test_compares_object_overrides_separately_from_placement(self):
        left = _object_change(_snapshot(), overrides={"wall_loops": 2})
        right = _object_change(left, overrides={"wall_loops": 4})

        result = comparison.compare(left, right)

        assert not result.placement_changed
        assert not result.changed_settings
        assert not result.profile_changed
        assert not result.source_changed
        assert [
            change.model_dump(mode="json") for change in result.changed_objects
        ] == [
            {"number": 2, "fields": ["wall_loops"]},
        ]

    def test_names_changed_object_features(self):
        left = _object_change(_snapshot())
        right = _object_change(
            left,
            filament=2,
            colors=[{"first": 0, "last": 2, "filament": 1}],
            supports=[{"first": 4, "last": 6, "mode": "block"}],
            modifiers=[
                {
                    "kind": "negative",
                    "x": 1,
                    "y": 2,
                    "z": 3,
                    "width": 4,
                    "depth": 5,
                    "height": 6,
                }
            ],
        )

        result = comparison.compare(left, right)

        assert not result.placement_changed
        assert len(result.changed_objects) == 1
        assert set(result.changed_objects[0].fields) == {
            "filament",
            "colors",
            "supports",
            "modifiers",
        }

    def test_ignores_object_edits_on_other_plates(self):
        left = _object_change(_snapshot())
        right = _object_change(left, plate=2, overrides={"top_shell_layers": 5})

        result = comparison.compare(left, right)

        assert not result.changed_objects
        assert not result.placement_changed

    def test_keeps_pose_changes_separate_from_paint(self):
        left = _object_change(_snapshot())
        right = _object_change(
            left, y=8, supports=[{"first": 1, "last": 2, "mode": "enforce"}]
        )

        result = comparison.compare(left, right)

        assert result.placement_changed
        assert result.changed_objects[0].fields == ("supports",)

    def test_ignores_a_passive_mesh_change(self):
        left = _snapshot()
        right = _snapshot(digests="abd", walls=8)

        result = comparison.compare(left, right)

        assert not result.source_changed
        assert not result.placement_changed
        assert not result.profile_changed
        assert not result.changed_settings
        assert result.left == left
        assert result.right == right

    def test_ignores_project_source_renumbering(self):
        remapped = _snapshot(digests="cba", active=(0, 3, 2), passive=1)

        result = comparison.compare(_snapshot(), remapped)

        assert not result.source_changed
        assert not result.placement_changed
        assert result.right.plan == remapped.plan

    def test_detects_an_exchange_at_fixed_positions(self):
        exchanged = _snapshot(digests="bac")

        result = comparison.compare(_snapshot(), exchanged)

        assert not result.source_changed
        assert result.placement_changed

    def test_detects_an_activated_mesh(self):
        activated = _snapshot(active=(0, 1, 3), passive=2)

        result = comparison.compare(_snapshot(), activated)

        assert result.source_changed
        assert result.placement_changed

    def test_counts_an_extra_copy_as_a_placement(self):
        copied = _snapshot(active=(0, 1, 2, 1))

        result = comparison.compare(_snapshot(), copied)

        assert not result.source_changed
        assert result.placement_changed

    def test_separates_active_inputs_from_the_originating_artifact(self):
        left = _snapshot()
        right = _reordered(left, [0, 2])

        result = comparison.compare(left, right)

        assert result.source_changed
        assert not result.artifact_changed

    def test_distinguishes_artifacts_with_identical_bytes(self):
        result = comparison.compare(_snapshot(), _snapshot(source_id=4))

        assert result.source_changed
        assert result.artifact_changed

    def test_compares_parts_of_an_imported_artifact(self):
        def imported(source):
            item = _snapshot()
            data = item.plan.model_dump(mode="json")
            data["extras"] = []
            data["project"] = {
                "format": "3mf",
                "parts": ["a" * 64, "b" * 64],
                "manifest_sha256": "e" * 64,
                "acknowledged": True,
            }
            config = data["configuration"]
            config["objects"] = [{**config["objects"][0], "source": source}]
            config["other_plates"] = []
            return item.model_copy(update={"plan": SlicePlan.model_validate(data)})

        result = comparison.compare(imported(0), imported(1))
        assert result.source_changed
        assert not result.artifact_changed

    def test_compares_the_approved_palette(self):
        left = _snapshot()
        data = left.plan.model_dump(mode="json")
        data["configuration"]["filaments"] = [
            {
                "profile_id": left.plan.profile.id,
                "profile_sha256": left.plan.profile.sha256,
                "color": "#CC00AA",
            }
        ]
        right = left.model_copy(update={"plan": SlicePlan.model_validate(data)})

        result = comparison.compare(left, right)

        assert result.profile_changed
        assert not result.placement_changed
        assert not result.source_changed

    def test_compares_inherited_expert_options(self):
        left = _snapshot()
        data = left.plan.model_dump(mode="json")
        data["configuration"]["settings"]["expert"] = {"overhang_fan_speed": 65}
        right = left.model_copy(update={"plan": SlicePlan.model_validate(data)})

        result = comparison.compare(left, right)

        assert result.changed_settings == ("overhang_fan_speed",)

    def test_compares_consumption_only_with_the_same_slots(self):
        def painted(color, weights):
            draft = _snapshot()
            data = draft.model_dump(mode="json")
            data["plan"]["configuration"]["filaments"] = [
                {
                    "profile_id": draft.plan.profile.id,
                    "profile_sha256": draft.plan.profile.sha256,
                    "color": item,
                }
                for item in ("#00CCAA", color)
            ]
            data["plan"]["additional_materials"] = [{"feed": None, "filament": None}]
            data["result"].update(grams=sum(weights), filament_grams=weights)
            return SliceStatus.model_validate(data)

        first = painted("#0000EE", [1.4, 1.5])
        second = painted("#0000EE", [1.5, 1.0])
        replaced = painted("#AAAA00", [1.5, 1.0])

        assert comparison.compare(first, second).filament_grams_delta == (0.1, -0.5)
        assert comparison.compare(first, replaced).filament_grams_delta is None
        assert comparison.compare(first, _snapshot()).filament_grams_delta is None
