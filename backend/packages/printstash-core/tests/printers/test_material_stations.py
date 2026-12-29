"""One tracker decides which station a printer has and hides its raw objects."""

from __future__ import annotations

from typing import Any

import pytest

from printstash_core.printers.material_stations import (
    STATION_STATUS_KEY,
    MaterialStation,
    NoStation,
    StationReport,
    StationSlots,
    StationTracker,
    StationUnread,
)

_READY = {"webhooks": {"state": "ready"}}
_MMU = {"num_gates": 1, "gate_status": [1], "gate_material": ["PLA"]}
_U1 = {"filament_exist": [True], "filament_type": ["PETG"]}


def _tracker(*names: str) -> StationTracker:
    tracker = StationTracker()
    tracker.announce(["webhooks", *names])
    return tracker


def _report(tracker: StationTracker, frame: dict[str, Any]) -> StationReport:
    return tracker.absorb(frame)[STATION_STATUS_KEY]


class TestStationTracker:
    def test_asks_only_for_listed_objects(self) -> None:
        tracker = _tracker("print_task_config", "filament_feed left", "save_variables")

        assert set(tracker.objects) == {"print_task_config", "filament_feed left"}

    def test_reports_one_station_when_two_answer(self) -> None:
        report = _report(
            _tracker("mmu", "print_task_config"),
            {**_READY, "mmu": _MMU, "print_task_config": _U1},
        )

        assert isinstance(report, StationSlots)
        assert report.station is MaterialStation.SNAPMAKER_U1
        assert [slot["material_type"] for slot in report.slots] == ["PETG"]

    def test_an_unused_object_gives_way_to_the_next_station(self) -> None:
        report = _report(
            _tracker("mmu", "print_task_config"),
            {**_READY, "mmu": _MMU, "print_task_config": {}},
        )

        assert isinstance(report, StationSlots)
        assert report.station is MaterialStation.HAPPY_HARE

    def test_merges_a_partial_frame(self) -> None:
        tracker = _tracker("mmu")
        tracker.absorb({**_READY, "mmu": _MMU})

        report = _report(tracker, {"mmu": {"gate_status": [0]}})

        assert isinstance(report, StationSlots)
        assert [slot["state"] for slot in report.slots] == ["empty"]

    def test_a_frame_about_something_else_repeats_no_report(self) -> None:
        tracker = _tracker("mmu")
        tracker.absorb({**_READY, "mmu": _MMU})

        assert tracker.absorb({"fan": {"speed": 0.5}}) == {"fan": {"speed": 0.5}}

    def test_an_object_of_another_shape_is_unread(self) -> None:
        report = _report(_tracker("mmu"), {**_READY, "mmu": {**_MMU, "num_gates": 400}})

        assert report == StationUnread()

    @pytest.mark.parametrize(
        ("frame", "expected"),
        [
            pytest.param(_READY, NoStation(), id="ready"),
            pytest.param(
                {"webhooks": {"state": "error"}}, StationUnread(), id="broken-config"
            ),
            pytest.param({}, StationUnread(), id="state-unknown"),
        ],
    )
    def test_only_a_ready_printer_can_lack_a_station(
        self, frame: dict[str, Any], expected: StationReport
    ) -> None:
        assert _report(_tracker(), frame) == expected

    def test_a_new_announcement_forgets_the_old_station(self) -> None:
        tracker = _tracker("mmu")
        tracker.absorb({**_READY, "mmu": _MMU})

        tracker.announce(["webhooks"])

        assert dict(tracker.objects) == {}
        assert _report(tracker, _READY) == NoStation()


class TestStationTrackerLanes:
    """``lane_data`` speaks only for a printer without a station object."""

    _WRITTEN = {"T0": {"lane": "0", "material": "PLA"}}

    def test_reports_the_written_lanes(self) -> None:
        tracker = _tracker("AFC_lane one")
        tracker.hear_lanes(self._WRITTEN)

        report = _report(tracker, _READY)

        assert isinstance(report, StationSlots)
        assert report.station is MaterialStation.MOONRAKER_LANES
        assert len(report.slots) == 1

    def test_keeps_the_lane_objects_out_of_the_frame(self) -> None:
        tracker = _tracker("AFC_lane one")
        lane = {"AFC_lane one": {"material": "PLA"}}

        assert set(tracker.absorb({**_READY, **lane})) == {
            "webhooks",
            STATION_STATUS_KEY,
        }

    def test_new_lanes_are_reported_with_the_next_frame(self) -> None:
        tracker = _tracker()
        tracker.absorb(_READY)
        tracker.hear_lanes(self._WRITTEN)

        assert isinstance(_report(tracker, {"fan": {}}), StationSlots)

    @pytest.mark.parametrize("written", [None, {}], ids=["never", "cleared"])
    def test_a_printer_nobody_writes_lanes_for_has_no_station(
        self, written: object
    ) -> None:
        tracker = _tracker()
        tracker.hear_lanes(written)

        assert _report(tracker, _READY) == NoStation()

    def test_a_lane_changer_that_wrote_nothing_yet_is_unread(self) -> None:
        tracker = _tracker("AFC", "AFC_lane one")
        tracker.hear_lanes(None)

        assert _report(tracker, _READY) == StationUnread()

    @pytest.mark.parametrize("written", [{"T0": "PLA"}, []])
    def test_lanes_of_another_shape_are_unread(self, written: object) -> None:
        tracker = _tracker()
        tracker.hear_lanes(written)

        assert _report(tracker, _READY) == StationUnread()

    def test_a_failed_reading_is_unread(self) -> None:
        tracker = _tracker()
        tracker.hear_lanes(self._WRITTEN)
        tracker.lose_lanes()

        assert _report(tracker, _READY) == StationUnread()

    def test_lanes_wait_for_a_ready_printer(self) -> None:
        tracker = _tracker()
        tracker.hear_lanes(self._WRITTEN)

        assert _report(tracker, {"webhooks": {"state": "error"}}) == StationUnread()

    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            pytest.param(["AFC_lane one"], True, id="lane-changer"),
            pytest.param([], True, id="plain"),
            pytest.param(["mmu", "AFC_lane one"], False, id="station-object"),
        ],
    )
    def test_reads_lanes_only_without_a_station_object(
        self, names: list[str], expected: bool
    ) -> None:
        assert _tracker(*names).reads_lanes is expected

    def test_reads_no_lanes_when_the_printer_lists_no_objects(self) -> None:
        tracker = StationTracker()
        tracker.announce(None)

        assert not tracker.reads_lanes

    def test_follows_at_most_the_largest_station_of_lanes(self) -> None:
        tracker = _tracker(*(f"AFC_lane {n}" for n in range(100)))

        assert len(tracker.objects) == 64
