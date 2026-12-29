"""``lane_data`` lists what somebody wrote about each lane, not what a sensor saw."""

from __future__ import annotations

from itertools import pairwise
from typing import Any

import pytest

from printstash_core.printers.moonraker_lanes import (
    LanePace,
    LaneReading,
    lane_material_slots,
)
from printstash_core.printers.station_slots import StationUnreadable

_AFC = {
    "T0": {
        "lane": "0",
        "material": "PLA",
        "vendor_name": "Sample Maker",
        "color": "#1F6FEB",
        "spool_id": 31,
        "weight": 640.5,
    },
    "T1": {"lane": "1", "material": "", "vendor_name": "", "color": "", "weight": 0},
}
_OLDER_AFC = {"lane1": {"material": "PETG", "color": "#E8590C", "spool_id": None}}
_HAPPY_HARE = {
    "lane0": {
        "lane": "0",
        "material": "ABS",
        "vendor_name": "Other Maker",
        "color": "2B8A3E",
        "spool_id": 7,
        "nozzle_temp": 200,
    },
    "lane1": {"lane": "1", "material": None, "color": None, "spool_id": None},
}
_ZMOD = {"lane2": {"lane": 2, "material": "PLA", "color": "#E8590C", "name": "Sample"}}
_CC2 = {"lane0": {"lane": "0", "material": "PETG", "color": "2B8A3EFF"}}


def _facts(written: object) -> list[tuple[Any, ...]]:
    return [
        (
            slot["slot_key"],
            slot["material_type"],
            slot["material_brand"],
            slot["color_hex"],
            slot["external_spool_id"],
        )
        for slot in lane_material_slots(written)
    ]


class TestLaneMaterialSlots:
    @pytest.mark.parametrize(
        ("written", "expected"),
        [
            pytest.param(
                _AFC,
                [
                    (
                        *("moonraker_lanes:0:0", "PLA", "Sample Maker"),
                        *("1F6FEB", 31),
                    ),
                    ("moonraker_lanes:0:1", None, None, None, None),
                ],
                id="afc",
            ),
            pytest.param(
                _OLDER_AFC,
                [("moonraker_lanes:0:1", "PETG", None, "E8590C", None)],
                id="older-afc",
            ),
            pytest.param(
                _HAPPY_HARE,
                [
                    ("moonraker_lanes:0:0", "ABS", "Other Maker", "2B8A3E", 7),
                    ("moonraker_lanes:0:1", None, None, None, None),
                ],
                id="happy-hare",
            ),
            pytest.param(
                _ZMOD,
                [("moonraker_lanes:0:2", "PLA", None, "E8590C", None)],
                id="zmod",
            ),
            pytest.param(
                _CC2,
                [("moonraker_lanes:0:0", "PETG", None, "2B8A3E", None)],
                id="carbon-2-community",
            ),
        ],
    )
    def test_reads_what_each_writer_leaves(
        self, written: object, expected: list[tuple[Any, ...]]
    ) -> None:
        assert _facts(written) == expected

    def test_never_claims_a_spool_is_present(self) -> None:
        slots = lane_material_slots(_AFC)

        assert {(slot["state"], slot["presence_basis"]) for slot in slots} == {
            ("unknown", "unknown")
        }

    def test_orders_lanes_by_number(self) -> None:
        written = {f"T{n}": {"lane": str(n), "material": "PLA"} for n in (10, 2, 0)}

        assert [slot["label"] for slot in lane_material_slots(written)] == [
            "Lane 0",
            "Lane 2",
            "Lane 10",
        ]

    def test_shows_a_spool_with_two_virtual_tools_once(self) -> None:
        written = {"T0": _AFC["T0"], "T4": {**_AFC["T0"], "lane": "4"}}

        assert [row[0] for row in _facts(written)] == ["moonraker_lanes:0:0"]

    def test_accepts_the_same_lane_written_twice_alike(self) -> None:
        written = {"T0": _AFC["T0"], "lane0": _AFC["T0"]}

        assert len(_facts(written)) == 1

    @pytest.mark.parametrize("spool", [0, -1, "31", True])
    def test_ignores_an_impossible_spool_number(self, spool: object) -> None:
        written = {"T0": {**_AFC["T0"], "spool_id": spool}}

        assert _facts(written)[0][-1] is None

    @pytest.mark.parametrize(
        "written",
        [
            pytest.param([], id="list"),
            pytest.param({"T0": "PLA"}, id="textual-record"),
            pytest.param({"T0": {"lane": "left", "material": "PLA"}}, id="named-lane"),
            pytest.param({"T0": {"lane": -1}}, id="negative-lane"),
            pytest.param({"T0": {"lane": True}}, id="flag-lane"),
            pytest.param({"T0": {"lane": 10**9}}, id="huge-lane"),
            pytest.param({"T0": {"lane": "9" * 5000}}, id="endless-lane"),
            pytest.param({"T" + "9" * 5000: {}}, id="endless-key"),
            pytest.param({"left": {"material": "PLA"}}, id="unnumbered-key"),
            pytest.param(
                {"T0": _AFC["T0"], "lane0": _HAPPY_HARE["lane0"]}, id="two-writers"
            ),
            pytest.param({f"T{n}": {"lane": n} for n in range(65)}, id="too-many"),
        ],
    )
    def test_refuses_what_it_cannot_tell_apart(self, written: object) -> None:
        with pytest.raises(StationUnreadable):
            lane_material_slots(written)


def _lane(material: str) -> dict[str, Any]:
    return {"AFC_lane one": {"material": material}}


_PRINTING = {"print_stats": {"state": "printing"}}
_IDLE = {"print_stats": {"state": "standby"}}


class TestLanePace:
    def test_waits_for_a_change_to_settle(self) -> None:
        pace = LanePace()
        pace.observe(_lane("PLA"), 0)
        pace.read(0, LaneReading.WRITTEN)
        pace.observe(_lane("PETG"), 10)

        assert [pace.due(now) for now in (10, 11.9, 12)] == [False, False, True]

    def test_reads_once_for_one_change(self) -> None:
        pace = LanePace()
        pace.observe(_lane("PLA"), 0)
        pace.observe(_lane("PETG"), 10)

        pace.read(12, LaneReading.WRITTEN)

        assert not pace.due(3600)

    @pytest.mark.parametrize(
        "frame", [_IDLE, _lane("PLA")], ids=["another-object", "first-report"]
    )
    def test_an_idle_printer_without_changes_is_left_alone(
        self, frame: dict[str, Any]
    ) -> None:
        pace = LanePace()
        pace.read(0, LaneReading.WRITTEN)

        pace.observe(frame, 1)

        assert not pace.due(3600)

    def test_reads_once_a_minute_while_printing(self) -> None:
        pace = LanePace()
        pace.read(0, LaneReading.WRITTEN)
        pace.observe(_PRINTING, 1)

        assert [pace.due(now) for now in (59, 60)] == [False, True]

    def test_a_change_while_printing_keeps_to_the_minute(self) -> None:
        pace = LanePace()
        pace.observe({**_PRINTING, **_lane("PLA")}, 0)
        pace.read(0, LaneReading.WRITTEN)
        pace.observe(_lane("PETG"), 5)

        assert [pace.due(now) for now in (30, 60)] == [False, True]

    def test_asks_ever_less_while_nobody_writes_lanes(self) -> None:
        pace = LanePace()
        pace.read(0, LaneReading.ABSENT)
        pace.observe(_PRINTING, 1)
        reads = []
        for now in range(0, 10 * 3600, 30):
            if pace.due(now):
                reads.append(now)
                pace.read(now, LaneReading.ABSENT)

        assert reads[:4] == [60, 180, 420, 900]
        assert [late - early for early, late in pairwise(reads[-3:])] == [3600, 3600]

    def test_follows_late_lanes_once_a_minute(self) -> None:
        pace = LanePace()
        pace.observe(_PRINTING, 0)
        pace.read(0, LaneReading.ABSENT)
        pace.read(120, LaneReading.WRITTEN)

        assert [pace.due(now) for now in (179, 180)] == [False, True]

    def test_a_new_print_asks_within_a_minute_again(self) -> None:
        pace = LanePace()
        pace.observe(_PRINTING, 0)
        for now in (60, 180, 420):
            pace.read(now, LaneReading.ABSENT)

        pace.observe(_IDLE, 430)
        pace.observe(_PRINTING, 440)

        assert [pace.due(now) for now in (479, 480)] == [False, True]

    def test_a_pause_does_not_restart_the_wait(self) -> None:
        pace = LanePace()
        pace.observe(_PRINTING, 0)
        pace.read(0, LaneReading.ABSENT)

        pace.observe({"print_stats": {"state": "paused"}}, 10)
        pace.observe(_PRINTING, 20)

        assert [pace.due(now) for now in (60, 120)] == [False, True]

    def test_stops_when_the_print_ends(self) -> None:
        pace = LanePace()
        pace.observe(_PRINTING, 0)
        pace.read(0, LaneReading.WRITTEN)

        pace.observe({"print_stats": {"state": "complete"}}, 30)

        assert not pace.due(3600)

    def test_tries_an_unreadable_list_again_after_a_minute(self) -> None:
        pace = LanePace()
        pace.read(0, LaneReading.UNREAD)

        assert [pace.due(now) for now in (59, 60)] == [False, True]
