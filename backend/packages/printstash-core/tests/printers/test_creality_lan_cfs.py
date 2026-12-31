"""Stock Creality firmware describes its CFS when asked, and only then."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from printstash_core.printers.creality_lan import CrealityLanClient
from printstash_core.printers.creality_lan_cfs import (
    QUESTION,
    CfsWatch,
    creality_lan_cfs_slots,
)
from printstash_core.printers.material_stations import (
    STATION_STATUS_KEY,
    MaterialStation,
    NoStation,
    StationReport,
    StationSlots,
    StationUnread,
)
from printstash_core.printers.station_slots import StationUnreadable

_CONNECTED = {"cfsConnect": 1}


def _record(position: object = 0, state: object = 2, **told: object) -> dict[str, Any]:
    return {
        "id": position,
        "state": state,
        "vendor": "Sample Maker",
        "type": "PLA",
        "color": "#01f6feb",
        "editStatus": 1,
        "percent": 80,
    } | told


def _unit(number: object = 1, *records: object, **told: object) -> dict[str, Any]:
    return {
        "id": number,
        "state": 1,
        "type": 0,
        "sn": "SAMPLE-UNIT",
        "materials": list(records),
    } | told


def _holder(**told: object) -> dict[str, Any]:
    return {"id": 0, "state": 0, "type": 1, "materials": [_record(state=1, **told)]}


def _boxes(*boxes: object) -> dict[str, Any]:
    return {"materialBoxs": list(boxes)}


def _answer(*records: object) -> dict[str, Any]:
    return {"boxsInfo": _boxes(_unit(1, *records))}


def _material(slot: dict[str, Any]) -> tuple[object, ...]:
    return tuple(
        slot.get(key) for key in ("material_type", "material_brand", "color_hex")
    )


class TestCrealityLanCfsSlots:
    def test_reads_a_tagged_spool(self) -> None:
        first, *others = creality_lan_cfs_slots(_boxes(_unit(1, _record())))

        assert first == {
            "slot_key": "creality_cfs:1:A",
            "label": "CFS 1 slot A",
            "state": "loaded",
            "presence_basis": "tag",
            "material_type": "PLA",
            "material_brand": "Sample Maker",
            "color_hex": "1F6FEB",
        }
        assert [slot["state"] for slot in others] == ["unknown"] * 3

    @pytest.mark.parametrize(
        ("record", "state", "basis"),
        [
            pytest.param(_record(state=1), "loaded", "unknown", id="typed-in"),
            pytest.param(
                _record(state=1, type="", vendor="", color=""),
                "loaded",
                "unknown",
                id="unrecognised",
            ),
            pytest.param(
                _record(state=1, type="", vendor="", color="", editStatus=0),
                "unknown",
                "unknown",
                id="blank-nobody-can-edit",
            ),
            pytest.param(_record(state=3), "unknown", "unknown", id="new-state"),
            pytest.param(_record(state=True), "unknown", "unknown", id="boolean"),
            pytest.param(_record(state="2"), "unknown", "unknown", id="textual"),
            pytest.param(_record(state=None), "unknown", "unknown", id="silent"),
        ],
    )
    def test_says_how_sure_a_slot_is(
        self, record: dict[str, Any], state: str, basis: str
    ) -> None:
        slot = creality_lan_cfs_slots(_boxes(_unit(1, record)))[0]

        assert (slot["state"], slot["presence_basis"]) == (state, basis)

    def test_an_empty_slot_names_no_earlier_material(self) -> None:
        slot = creality_lan_cfs_slots(_boxes(_unit(1, _record(state=0))))[0]

        assert (slot["state"], _material(slot)) == ("empty", (None, None, None))

    @pytest.mark.parametrize(
        ("color", "shown"),
        [
            pytest.param("#0e8590c", "E8590C", id="padded"),
            pytest.param("#e8590c", "E8590C", id="plain"),
            pytest.param("#1e8590c", None, id="other-digit"),
            pytest.param("orange", None, id="name"),
            pytest.param(0xE8590C, None, id="number"),
        ],
    )
    def test_reads_a_color(self, color: object, shown: str | None) -> None:
        slot = creality_lan_cfs_slots(_boxes(_unit(1, _record(color=color))))[0]

        assert slot["color_hex"] == shown

    def test_a_unit_that_is_not_on_leaves_its_slots_unknown(self) -> None:
        slots = creality_lan_cfs_slots(_boxes(_unit(1, _record(), state=0)))

        assert [slot["state"] for slot in slots] == ["unknown"] * 4
        assert {_material(slot) for slot in slots} == {(None, None, None)}

    def test_orders_units_the_printer_lists_in_any_order(self) -> None:
        slots = creality_lan_cfs_slots(_boxes(*(_unit(n) for n in (4, 2, 1, 3))))

        assert len(slots) == 16
        assert [slot["label"] for slot in slots[::4]] == [
            f"CFS {number} slot A" for number in (1, 2, 3, 4)
        ]

    def test_shows_a_named_external_spool_as_declared(self) -> None:
        spool = creality_lan_cfs_slots(_boxes(_holder(), _unit()))[-1]

        assert (
            spool["slot_key"],
            spool["state"],
            spool["presence_basis"],
            spool["material_type"],
        ) == ("creality_cfs:external", "unknown", "declared", "PLA")

    @pytest.mark.parametrize(
        "holder",
        [_holder(type=""), {"id": 0, "type": 1}, {"type": 1, "materials": [7]}],
        ids=["unnamed", "no-list", "malformed"],
    )
    def test_leaves_out_an_external_spool_nobody_named(
        self, holder: dict[str, Any]
    ) -> None:
        assert len(creality_lan_cfs_slots(_boxes(holder, _unit()))) == 4

    def test_keeps_a_long_name_within_what_a_slot_stores(self) -> None:
        slot = creality_lan_cfs_slots(_boxes(_unit(1, _record(type="P" * 5000))))[0]

        assert slot["material_type"] == "P" * 128

    @pytest.mark.parametrize(
        "boxes",
        [
            pytest.param({}, id="no-list"),
            pytest.param({"materialBoxs": {"id": 1}}, id="not-a-list"),
            pytest.param(_boxes(), id="empty-list"),
            pytest.param(_boxes(_holder()), id="holder-alone"),
            pytest.param(_boxes("CFS"), id="text"),
            pytest.param(_boxes(_unit(type=2)), id="another-kind"),
            pytest.param(_boxes(_unit(type=False)), id="boolean-kind"),
            pytest.param(_boxes(_unit()) | {"cfsName": "RACK030"}, id="spool-rack"),
            pytest.param(_boxes(_unit(0)), id="unit-0"),
            pytest.param(_boxes(_unit(5)), id="unit-5"),
            pytest.param(_boxes(_unit("1")), id="textual-unit"),
            pytest.param(_boxes(_unit(1), _unit(1)), id="repeated-unit"),
            pytest.param(_boxes(_unit(materials=None)), id="no-slots"),
            pytest.param(_boxes(_unit(1, _record(4))), id="slot-4"),
            pytest.param(_boxes(_unit(1, _record(), _record())), id="repeated-slot"),
            pytest.param(_boxes(*[_unit(n) for n in range(1, 500)]), id="hundreds"),
        ],
    )
    def test_refuses_an_unknown_layout(self, boxes: dict[str, Any]) -> None:
        with pytest.raises(StationUnreadable):
            creality_lan_cfs_slots(boxes)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def watch(clock: _Clock) -> CfsWatch:
    """A connection that just asked its first question."""
    watch = CfsWatch(clock)
    watch.hear({"state": 0, **_CONNECTED})
    assert watch.question() == QUESTION
    return watch


def _report(watch: CfsWatch) -> StationReport:
    return watch.status()[STATION_STATUS_KEY]


def _states(watch: CfsWatch) -> list[str]:
    report = _report(watch)
    assert isinstance(report, StationSlots)
    assert report.station is MaterialStation.CREALITY_CFS
    return [slot["state"] for slot in report.slots]


class TestCfsWatch:
    @pytest.mark.parametrize(
        "greeting", [{"state": 0}, {"cfsConnect": "1"}], ids=["absent", "textual"]
    )
    def test_never_asks_a_printer_that_mentions_no_cfs(
        self, clock: _Clock, greeting: dict[str, object]
    ) -> None:
        watch = CfsWatch(clock)
        watch.hear(greeting)

        assert watch.question() is None
        assert _report(watch) == StationUnread()

    def test_a_printer_that_says_it_has_none_has_no_station(
        self, clock: _Clock
    ) -> None:
        watch = CfsWatch(clock)
        watch.hear({"cfsConnect": 0})

        assert watch.question() is None
        assert _report(watch) == NoStation()

    def test_says_nothing_until_the_first_answer(self, watch: CfsWatch) -> None:
        assert not watch.has_news
        assert watch.status() == {}

        watch.hear(_answer(_record()))

        assert watch.has_news
        assert _states(watch)[0] == "loaded"
        assert not watch.has_news

    def test_asks_again_once_a_minute(self, watch: CfsWatch, clock: _Clock) -> None:
        watch.hear(_answer(_record()))
        clock.now += 59.9
        assert watch.question() is None

        clock.now += 0.1

        assert watch.question() == QUESTION

    def test_an_unanswered_question_makes_the_slots_unread(
        self, watch: CfsWatch, clock: _Clock
    ) -> None:
        watch.hear(_answer(_record()))
        clock.now += 60
        watch.question()
        clock.now += 14.9
        assert watch.question() is None
        assert isinstance(_report(watch), StationSlots)

        clock.now += 0.1

        assert watch.question() is None
        assert _report(watch) == StationUnread()

    def test_an_answer_of_another_shape_is_unread(self, watch: CfsWatch) -> None:
        watch.hear({"boxsInfo": _boxes(_unit(9))})

        assert _report(watch) == StationUnread()

    def test_a_part_of_the_answer_is_no_answer(self, watch: CfsWatch) -> None:
        watch.hear({"boxsInfo": {"enable": 1}})
        assert watch.status() == {}

        watch.hear(_answer(_record()))

        assert _states(watch)[0] == "loaded"

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param(
                {"materialState": {"boxId": 1, "materialId": 2, "state": 0}},
                id="slot",
            ),
            pytest.param({"boxState": {"id": 1, "state": 0}}, id="unit"),
            pytest.param(_answer(), id="unasked-list"),
        ],
    )
    def test_a_mentioned_change_brings_the_question_forward(
        self, watch: CfsWatch, clock: _Clock, change: dict[str, object]
    ) -> None:
        watch.hear(_answer(_record()))
        clock.now += 1

        watch.hear(change)

        assert watch.question() is None
        clock.now += 9
        assert watch.question() == QUESTION
        assert _states(watch)[0] == "loaded"

    def test_a_spool_running_down_is_no_change(
        self, watch: CfsWatch, clock: _Clock
    ) -> None:
        slot = {"boxId": 1, "materialId": 0, "state": 1, "editStatus": 1}
        watch.hear({"materialState": slot | {"percent": 50}})
        watch.hear(_answer(_record()))
        clock.now += 10
        assert watch.question() == QUESTION
        watch.hear(_answer(_record()))

        for percent in range(49, 40, -1):
            clock.now += 5
            watch.hear({"materialState": slot | {"percent": percent}})

        assert watch.question() is None

    @pytest.mark.parametrize(
        "said",
        [None, 3, {}, {"boxId": 9, "materialId": 0}, {"boxId": [1], "materialId": 0}],
        ids=["null", "number", "blank", "unit-9", "list"],
    )
    def test_ignores_a_change_of_no_known_slot(
        self, watch: CfsWatch, clock: _Clock, said: object
    ) -> None:
        watch.hear(_answer(_record()))
        clock.now += 30

        watch.hear({"materialState": said})

        assert watch.question() is None

    def test_two_listeners_do_not_set_each_other_off(self, clock: _Clock) -> None:
        """Every client hears every answer, also the one another client asked for."""
        listeners = [CfsWatch(clock), CfsWatch(clock)]
        for listener in listeners:
            listener.hear(_CONNECTED)
        asked = 0
        for _ in range(600):
            for asking in listeners:
                if asking.question():
                    asked += 1
                    for listener in listeners:
                        listener.hear(_answer(_record()))
            clock.now += 1

        assert asked <= 20

    def test_a_disconnected_cfs_stops_the_questions(
        self, watch: CfsWatch, clock: _Clock
    ) -> None:
        watch.hear(_answer(_record()))
        watch.hear({"cfsConnect": 0})
        clock.now += 600

        assert watch.question() is None
        assert _report(watch) == NoStation()

    def test_a_reconnected_cfs_is_asked_again(
        self, watch: CfsWatch, clock: _Clock
    ) -> None:
        watch.hear({"cfsConnect": 0})
        clock.now += 30
        watch.hear(_CONNECTED)

        assert watch.question() == QUESTION
        watch.hear(_answer(_record(state=0)))
        assert _states(watch)[0] == "empty"


class _Socket:
    """Answers the CFS question the way the firmware does: as one more message."""

    def __init__(self, *greeting: dict[str, object]) -> None:
        self.waiting: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[str] = []
        self.opened = 0
        for message in greeting:
            self.waiting.put_nowait(json.dumps(message))

    @asynccontextmanager
    async def connect(self, _url: str, **_options: Any) -> AsyncGenerator[_Socket]:
        self.opened += 1
        yield self

    async def send(self, message: str) -> None:
        self.sent.append(message)
        self.waiting.put_nowait(json.dumps(_answer(_record())))

    async def recv(self) -> str:
        return await self.waiting.get()


def _client(socket: _Socket) -> CrealityLanClient:
    return CrealityLanClient("ws://192.0.2.7:9999", websocket_connector=socket.connect)


@pytest.mark.asyncio
class TestCrealityLanClient:
    async def test_asks_over_the_connection_that_follows_the_status(self) -> None:
        socket = _Socket({"state": 0, **_CONNECTED})
        stop = asyncio.Event()
        seen: list[dict[str, Any]] = []

        async def record(status: dict[str, Any]) -> None:
            seen.append(status)
            if STATION_STATUS_KEY in status:
                stop.set()

        async with asyncio.timeout(5):
            await _client(socket).subscribe_status(record, stop_event=stop)

        assert (socket.opened, socket.sent) == (1, [QUESTION])
        assert isinstance(seen[-1][STATION_STATUS_KEY], StationSlots)
        assert seen[-1]["print_stats"] == seen[0]["print_stats"]

    async def test_a_single_status_reading_asks_nothing(self) -> None:
        socket = _Socket({"state": 0, **_CONNECTED})

        answer = await _client(socket).query_status()

        assert socket.sent == []
        assert STATION_STATUS_KEY not in answer["result"]["status"]
