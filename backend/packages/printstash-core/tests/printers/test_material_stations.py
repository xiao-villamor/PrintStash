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
