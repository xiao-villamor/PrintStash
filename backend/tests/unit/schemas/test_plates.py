"""A plate layout is listed only once its derivative is ready.

Before then the layout is unknown, and after a skip there is none; a response
carrying plates in either state would show the model page a layout nobody
derived, and a ready one without plates would hide a project's plates. A plate
offers its rectangle exactly when no placement issue is named, so a reader
never selects a plate the build does not confirm.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.modules.media.three_mf_plates import PlatePlacementIssue
from app.schemas.jobs import DerivativeStatus
from app.schemas.plates import FilePlateRead, FilePlatesRead, PlateRegionRead

PLATE = FilePlateRead(
    number=1,
    name="Main parts",
    object_count=1,
    image_url=None,
    region=PlateRegionRead(min_x=0.0, min_y=0.0, max_x=256.0, max_y=256.0),
)
UNPLACED = PLATE.model_copy(update={"region": None})


class TestFilePlatesRead:
    def test_lists_the_plates_of_a_ready_layout(self) -> None:
        layout = FilePlatesRead(
            state=DerivativeStatus.READY, placement_issue=None, plates=[PLATE]
        )

        assert layout.plates == [PLATE]

    def test_lists_plates_without_regions_under_a_placement_issue(self) -> None:
        layout = FilePlatesRead(
            state=DerivativeStatus.READY,
            placement_issue=PlatePlacementIssue.MISMATCH,
            plates=[UNPLACED],
        )

        assert layout.plates == [UNPLACED]

    @pytest.mark.parametrize(
        "state",
        [DerivativeStatus.PENDING, DerivativeStatus.SKIPPED, DerivativeStatus.FAILED],
    )
    def test_accepts_an_empty_layout_that_is_not_ready(self, state) -> None:
        assert FilePlatesRead(state=state, placement_issue=None, plates=[]).plates == []

    @pytest.mark.parametrize(
        "state",
        [DerivativeStatus.PENDING, DerivativeStatus.SKIPPED, DerivativeStatus.FAILED],
    )
    def test_refuses_plates_before_the_layout_is_ready(self, state) -> None:
        with pytest.raises(ValidationError, match="plates_require_a_ready_layout"):
            FilePlatesRead(state=state, placement_issue=None, plates=[PLATE])

    def test_refuses_a_ready_layout_without_plates(self) -> None:
        with pytest.raises(ValidationError, match="plates_require_a_ready_layout"):
            FilePlatesRead(
                state=DerivativeStatus.READY, placement_issue=None, plates=[]
            )

    @pytest.mark.parametrize(
        ("issue", "plate"),
        [
            pytest.param(None, UNPLACED, id="region-missing"),
            pytest.param(PlatePlacementIssue.MISMATCH, PLATE, id="region-unverified"),
        ],
    )
    def test_refuses_regions_that_contradict_the_issue(self, issue, plate) -> None:
        with pytest.raises(ValidationError, match="plate_regions_contradict"):
            FilePlatesRead(
                state=DerivativeStatus.READY, placement_issue=issue, plates=[plate]
            )

    def test_refuses_an_issue_without_plates(self) -> None:
        with pytest.raises(ValidationError, match="placement_issue_requires_plates"):
            FilePlatesRead(
                state=DerivativeStatus.PENDING,
                placement_issue=PlatePlacementIssue.MISMATCH,
                plates=[],
            )
