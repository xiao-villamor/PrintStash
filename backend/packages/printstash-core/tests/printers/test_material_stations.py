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
from printstash_core.printers.moonraker_lanes import LaneReading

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


class TestStationTrackerQidiExtras:
    """A QIDI Q2 names no slot while its Box is off."""

    @pytest.mark.parametrize(
        "extras", [{}, {"boxes": None}, {"boxes": []}], ids=["empty", "null", "none"]
    )
    def test_a_silent_box_is_unread(self, extras: dict[str, Any]) -> None:
        report = _report(_tracker("box_extras"), {**_READY, "box_extras": extras})

        assert report == StationUnread()

    def test_gives_way_to_another_station_while_silent(self) -> None:
        report = _report(
            _tracker("box_extras", "mmu"), {**_READY, "box_extras": {}, "mmu": _MMU}
        )

        assert isinstance(report, StationSlots)
        assert report.station is MaterialStation.HAPPY_HARE

    def test_asks_for_the_printers_filament_list(self) -> None:
        assert _tracker("box_extras").may_have_qidi_box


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

    @pytest.mark.parametrize(
        ("names", "written", "reading"),
        [
            pytest.param([], _WRITTEN, LaneReading.WRITTEN, id="written"),
            pytest.param([], None, LaneReading.ABSENT, id="nobody-writes"),
            pytest.param(["AFC"], None, LaneReading.UNREAD, id="changer-starting"),
            pytest.param([], [], LaneReading.UNREAD, id="another-shape"),
        ],
    )
    def test_says_what_a_reading_brought_back(
        self, names: list[str], written: object, reading: LaneReading
    ) -> None:
        assert _tracker(*names).hear_lanes(written) is reading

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

    def test_follows_at_most_the_largest_station_of_lanes(self) -> None:
        tracker = _tracker(*(f"AFC_lane {n}" for n in range(100)))

        assert len(tracker.objects) == 64


class TestStationTrackerWithoutAList:
    """A failed object list hides no station and proves none missing."""

    @staticmethod
    def _unlisted() -> StationTracker:
        tracker = StationTracker()
        tracker.announce(None)
        return tracker

    @pytest.mark.parametrize(
        ("status", "station"),
        [
            pytest.param(
                {"multi_color_controller": {"box_count": 1, "box": {}}},
                MaterialStation.QIDI_BOX,
                id="qidi-box",
            ),
            pytest.param(
                {"box_extras": {"boxes": [{"filament_info": []}]}},
                MaterialStation.QIDI_BOX,
                id="qidi-box-extras",
            ),
            pytest.param(
                {"box": {"T1": {"state": "connect"}}},
                MaterialStation.CREALITY_CFS,
                id="cfs",
            ),
            pytest.param(
                {"print_task_config": _U1}, MaterialStation.SNAPMAKER_U1, id="u1"
            ),
            pytest.param({"mmu": _MMU}, MaterialStation.HAPPY_HARE, id="happy-hare"),
        ],
    )
    def test_asks_for_every_station(
        self, status: dict[str, Any], station: MaterialStation
    ) -> None:
        tracker = self._unlisted()
        unanswered = {
            name: dict.fromkeys(fields or ())
            for name, fields in tracker.objects.items()
        }

        report = _report(tracker, {**_READY, **unanswered, **status})

        assert isinstance(report, StationSlots)
        assert report.station is station

    @pytest.mark.parametrize("fields", [True, False], ids=["null-fields", "left-out"])
    def test_silence_is_unread(self, fields: bool) -> None:
        tracker = self._unlisted()
        silence = {
            name: dict.fromkeys(asked or ()) if fields else {}
            for name, asked in tracker.objects.items()
        }

        assert _report(tracker, {**_READY, **silence}) == StationUnread()

    def test_reports_the_written_lanes(self) -> None:
        tracker = self._unlisted()
        assert tracker.reads_lanes
        tracker.hear_lanes({"T0": {"lane": "0", "material": "PLA"}})

        report = _report(tracker, _READY)

        assert isinstance(report, StationSlots)
        assert report.station is MaterialStation.MOONRAKER_LANES

    def test_unwritten_lanes_stay_unread(self) -> None:
        tracker = self._unlisted()
        tracker.hear_lanes(None)

        assert _report(tracker, _READY) == StationUnread()

    def test_a_station_object_outranks_written_lanes(self) -> None:
        tracker = self._unlisted()
        tracker.hear_lanes({"T0": {"lane": "0", "material": "PLA"}})

        report = _report(tracker, {**_READY, "mmu": _MMU})

        assert isinstance(report, StationSlots)
        assert report.station is MaterialStation.HAPPY_HARE
