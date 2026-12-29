"""A Flashforge material station says only what its /detail answer holds.

A slot the printer does not describe must stay unknown: shown as empty, it
would send a person to load a spool that is already there.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from printstash_core.printers.flashforge import FlashForgeClient
from printstash_core.printers.flashforge_station import STATION_FEED_KEY
from printstash_core.printers.material_stations import (
    STATION_STATUS_KEY,
    MaterialStation,
    NoStation,
    StationReport,
    StationSlots,
    StationUnread,
)

AD5X = 38
CREATOR_5 = 40
ADVENTURER_5M = 35


def _slot(number: int, **over: object) -> dict[str, object]:
    return {
        "slotId": number,
        "hasFilament": True,
        "materialName": "PLA",
        "materialColor": "#1F6FEB",
        **over,
    }


def _station(*slots: dict[str, object], **over: object) -> dict[str, object]:
    return {"slotCnt": len(slots), "currentSlot": 0, "slotInfos": list(slots), **over}


async def _status(**detail: object) -> dict[str, Any]:
    body = {"code": 0, "detail": {"status": "ready", "pid": AD5X, **detail}}
    client = FlashForgeClient(
        "http://printer.test:8898",
        serial="fake-serial",
        check_code="fake-code",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
    )
    return (await client.query_status())["result"]["status"]


async def _report(**detail: object) -> StationReport:
    return (await _status(**detail))[STATION_STATUS_KEY]


async def _slots(**detail: object) -> tuple[dict[str, Any], ...]:
    report = await _report(**detail)
    assert isinstance(report, StationSlots)
    return report.slots


async def _feed(**detail: object) -> object:
    return (await _status(**detail))[STATION_FEED_KEY]


@pytest.mark.asyncio
class TestSlots:
    @pytest.mark.parametrize("pid", [AD5X, CREATOR_5])
    async def test_reads_each_slot(self, pid: int) -> None:
        report = await _report(
            pid=pid,
            matlStationInfo=_station(
                _slot(1), _slot(2, materialName="PETG", materialColor="#e8590c")
            ),
        )

        assert report == StationSlots(
            MaterialStation.FLASHFORGE_STATION,
            (
                {
                    "slot_key": "flashforge_station:0:1",
                    "label": "Slot 1",
                    "state": "loaded",
                    "presence_basis": "unknown",
                    "material_type": "PLA",
                    "color_hex": "1F6FEB",
                },
                {
                    "slot_key": "flashforge_station:0:2",
                    "label": "Slot 2",
                    "state": "loaded",
                    "presence_basis": "unknown",
                    "material_type": "PETG",
                    "color_hex": "E8590C",
                },
            ),
        )

    @pytest.mark.parametrize(
        ("reported", "state"),
        [
            (True, "loaded"),
            (1, "loaded"),
            (False, "empty"),
            (0, "empty"),
            (None, "unknown"),
            (2, "unknown"),
            ("true", "unknown"),
        ],
    )
    async def test_takes_presence_only_from_the_printer(
        self, reported: object, state: str
    ) -> None:
        (slot,) = await _slots(matlStationInfo=_station(_slot(1, hasFilament=reported)))

        assert slot["state"] == state

    async def test_an_empty_slot_names_no_material(self) -> None:
        (slot,) = await _slots(matlStationInfo=_station(_slot(1, hasFilament=False)))

        assert (slot.get("material_type"), slot.get("color_hex")) == (None, None)

    @pytest.mark.parametrize("name", ["", "?", " ", None, 4])
    async def test_a_loaded_slot_can_have_no_material(self, name: object) -> None:
        (slot,) = await _slots(matlStationInfo=_station(_slot(1, materialName=name)))

        assert (slot["state"], slot["material_type"]) == ("loaded", None)

    @pytest.mark.parametrize("color", ["", "blue", "#12", None, 255])
    async def test_drops_a_color_it_cannot_read(self, color: object) -> None:
        (slot,) = await _slots(matlStationInfo=_station(_slot(1, materialColor=color)))

        assert (slot["material_type"], slot["color_hex"]) == ("PLA", None)

    async def test_a_counted_slot_without_a_description_is_unknown(self) -> None:
        slots = await _slots(
            matlStationInfo=_station(_slot(1), _slot(3), slotCnt=4),
        )

        assert [slot["state"] for slot in slots] == [
            *("loaded", "unknown", "loaded", "unknown"),
        ]

    async def test_orders_the_slots_by_number(self) -> None:
        slots = await _slots(matlStationInfo=_station(_slot(2), _slot(1)))

        assert [slot["label"] for slot in slots] == ["Slot 1", "Slot 2"]


@pytest.mark.asyncio
class TestStationPresence:
    @pytest.mark.parametrize("connected", [False, 0])
    async def test_a_disconnected_station_has_no_slots(self, connected: object) -> None:
        report = await _report(
            hasMatlStation=connected, matlStationInfo=_station(_slot(1))
        )

        assert report == NoStation()

    @pytest.mark.parametrize("connected", [True, 1])
    async def test_a_connected_station_shows_its_slots(self, connected: object) -> None:
        slots = await _slots(
            hasMatlStation=connected, matlStationInfo=_station(_slot(1))
        )

        assert len(slots) == 1

    async def test_a_printer_without_station_fields_has_none(self) -> None:
        assert await _report(pid=ADVENTURER_5M) == NoStation()

    async def test_a_station_of_zero_slots_is_none(self) -> None:
        assert await _report(matlStationInfo=_station()) == NoStation()

    @pytest.mark.parametrize(
        "detail",
        [
            pytest.param({}, id="ad5x-without-fields"),
            pytest.param({"pid": CREATOR_5}, id="creator-without-fields"),
            pytest.param({"pid": 99, "nozzleCnt": 4}, id="four-nozzles"),
            pytest.param(
                {"pid": ADVENTURER_5M, "hasMatlStation": True}, id="connected-only"
            ),
            pytest.param(
                {"hasMatlStation": True, "matlStationInfo": _station()},
                id="connected-with-zero-slots",
            ),
            pytest.param({"matlStationInfo": "busy"}, id="not-an-object"),
            pytest.param({"matlStationInfo": {"slotCnt": 4}}, id="no-slot-list"),
            pytest.param({"matlStationInfo": {"slotInfos": []}}, id="no-count"),
            pytest.param({"matlStationInfo": _station(slotCnt=65)}, id="too-many"),
            pytest.param(
                {"matlStationInfo": _station(_slot(1), _slot(1))}, id="same-number"
            ),
            pytest.param({"matlStationInfo": _station(_slot(0))}, id="number-zero"),
            pytest.param(
                {"matlStationInfo": _station(_slot(1, slotId=True))},
                id="number-not-an-integer",
            ),
            pytest.param(
                {"matlStationInfo": {"slotCnt": 1, "slotInfos": [None]}},
                id="slot-not-an-object",
            ),
        ],
    )
    async def test_an_unclear_answer_is_unread(self, detail: dict[str, object]) -> None:
        assert await _report(**detail) == StationUnread()

    async def test_an_unclear_station_keeps_the_live_status(self) -> None:
        status = await _status(matlStationInfo="busy", rightTemp=210)

        assert status["extruder"]["temperature"] == 210


@pytest.mark.asyncio
class TestSlotInUse:
    async def test_names_the_current_slot(self) -> None:
        feed = await _feed(matlStationInfo=_station(_slot(1), _slot(2), currentSlot=2))

        assert feed == {"slot_key": "flashforge_station:0:2"}

    @pytest.mark.parametrize("current", [0, 3, -1, None, True, "slot 1"])
    async def test_names_none_outside_the_station(self, current: object) -> None:
        feed = await _feed(
            matlStationInfo=_station(_slot(1), _slot(2), currentSlot=current)
        )

        assert feed == {"slot_key": None}

    @pytest.mark.parametrize("station", [None, "busy", {"currentSlot": 1}])
    async def test_names_none_without_a_readable_station(self, station: object) -> None:
        assert await _feed(matlStationInfo=station) == {"slot_key": None}
