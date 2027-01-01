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


class TestCompare:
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

    def test_distinguishes_artifacts_with_identical_bytes(self):
        result = comparison.compare(_snapshot(), _snapshot(source_id=4))

        assert result.source_changed
