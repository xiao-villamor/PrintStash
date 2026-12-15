"""A chosen AMS feed holds the job when the loaded slot no longer matches it.

The slot rows are the reconciled material state; each case is one observed
slot and the hold reason the dispatch must report for it.
"""

from types import SimpleNamespace

import pytest

from app.db.models import FeedHoldReason, MaterialSlotState
from app.modules.printing import feed_assignments
from app.schemas.feed_assignments import FeedSelection

SELECTION = FeedSelection(
    filament_index=0,
    slot_key="ams:0:1",
    expected_material="PLA",
    expected_color="#FF0000",
)


def _observed_slot(**fields: object) -> SimpleNamespace:
    values = {
        "state": MaterialSlotState.LOADED,
        "material_type": "pla",
        "color_hex": "#ff0000",
    }
    return SimpleNamespace(**(values | fields))


class TestSelectionReason:
    @pytest.mark.parametrize(
        ("slots", "reason"),
        [
            ({}, FeedHoldReason.UNIT_MISSING),
            ({"ams:0:2": _observed_slot()}, FeedHoldReason.STATE_UNKNOWN),
            (
                {"ams:0:1": _observed_slot(state=MaterialSlotState.EMPTY)},
                FeedHoldReason.SLOT_EMPTY,
            ),
            (
                {"ams:0:1": _observed_slot(material_type=None)},
                FeedHoldReason.STATE_UNKNOWN,
            ),
            (
                {"ams:0:1": _observed_slot(material_type="PETG")},
                FeedHoldReason.MATERIAL_CHANGED,
            ),
            ({"ams:0:1": _observed_slot(color_hex=None)}, FeedHoldReason.STATE_UNKNOWN),
            (
                {"ams:0:1": _observed_slot(color_hex="#00FF00")},
                FeedHoldReason.COLOR_CHANGED,
            ),
            ({"ams:0:1": _observed_slot()}, None),
        ],
        ids=[
            "unit-missing",
            "slot-missing",
            "empty",
            "unknown-material",
            "material",
            "unknown-color",
            "color",
            "match",
        ],
    )
    def test_names_the_hold_for_the_observed_slot(
        self, slots: dict, reason: FeedHoldReason | None
    ) -> None:
        assert feed_assignments.selection_reason(SELECTION, slots) == reason


class TestStartEvidence:
    def test_reply_without_evidence_changes_nothing(self) -> None:
        assert feed_assignments._record_start_evidence(None, 1, {}) is None  # pyright: ignore[reportArgumentType]

    def test_empty_usage_reads_nothing(self) -> None:
        assert feed_assignments.record_usage(None, 1, {}) is None  # pyright: ignore[reportArgumentType]
