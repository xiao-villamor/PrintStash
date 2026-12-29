"""A Canvas names its trays when asked, and a printer without one is never asked."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from pycentauri.client import PrinterError, RequestTimeoutError

from printstash_core.printers.elegoo_canvas import CanvasWatch, elegoo_canvas_report
from printstash_core.printers.material_stations import (
    STATION_STATUS_KEY,
    MaterialStation,
    NoStation,
    StationReport,
    StationSlots,
    StationUnread,
)


def _tray(number: object = 0, status: object = 1, **told: object) -> dict[str, Any]:
    return {
        "tray_id": number,
        "status": status,
        "brand": "Sample Maker",
        "filament_type": "PLA",
        "filament_name": "PLA Sample",
        "filament_color": "#1f6feb",
        "min_nozzle_temp": 200,
        "max_nozzle_temp": 230,
    } | told


def _unit(number: object, *trays: object, **told: object) -> dict[str, Any]:
    return {"canvas_id": number, "connected": 1, "tray_list": list(trays)} | told


def _canvas(*units: object) -> dict[str, Any]:
    return {"active_canvas_id": 0, "active_tray_id": -1, "canvas_list": list(units)}


def _slots(described: object) -> tuple[dict[str, Any], ...]:
    report = elegoo_canvas_report(described)
    assert isinstance(report, StationSlots)
    assert report.station is MaterialStation.ELEGOO_CANVAS
    return report.slots


def _material(slot: dict[str, Any]) -> tuple[object, ...]:
    return tuple(
        slot.get(key) for key in ("material_type", "material_brand", "color_hex")
    )


class TestElegooCanvasReport:
    def test_reads_a_tray(self) -> None:
        assert _slots(_canvas(_unit(0, _tray()))) == (
            {
                "slot_key": "elegoo_canvas:0:1",
                "label": "Canvas 1 slot 1",
                "state": "loaded",
                "presence_basis": "unknown",
                "material_type": "PLA",
                "material_brand": "Sample Maker",
                "color_hex": "1F6FEB",
            },
        )

    @pytest.mark.parametrize(
        ("status", "state"),
        [
            pytest.param(0, "empty", id="empty"),
            pytest.param(1, "loaded", id="preloaded"),
            pytest.param(2, "loaded", id="in-use"),
            pytest.param(3, "unknown", id="new-code"),
            pytest.param(True, "unknown", id="boolean"),
            pytest.param("1", "unknown", id="textual"),
            pytest.param(None, "unknown", id="silent"),
        ],
    )
    def test_reads_whether_a_tray_holds_filament(
        self, status: object, state: str
    ) -> None:
        (slot,) = _slots(_canvas(_unit(0, _tray(status=status))))

        assert slot["state"] == state

    def test_an_empty_tray_names_no_earlier_material(self) -> None:
        (slot,) = _slots(_canvas(_unit(0, _tray(status=0))))

        assert _material(slot) == (None, None, None)

    def test_a_tray_nobody_set_up_names_nothing(self) -> None:
        (slot,) = _slots(_canvas(_unit(0, _tray(min_nozzle_temp=0, max_nozzle_temp=0))))

        assert (slot["state"], _material(slot)) == ("loaded", (None, None, None))

    @pytest.mark.parametrize(
        "name",
        ["\ufffd\ufffdA", "A\x01", 7, None, ""],
        ids=["undecodable", "control", "number", "null", "blank"],
    )
    def test_a_name_that_is_no_text_is_left_out(self, name: object) -> None:
        (slot,) = _slots(_canvas(_unit(0, _tray(filament_type=name))))

        assert _material(slot) == (None, None, "1F6FEB")

    def test_keeps_a_long_name_within_what_a_slot_stores(self) -> None:
        (slot,) = _slots(_canvas(_unit(0, _tray(filament_type="P" * 5000))))

        assert slot["material_type"] == "P" * 128

    def test_orders_units_with_their_trays(self) -> None:
        slots = _slots(
            _canvas(_unit(1, _tray(1), _tray(0)), _unit(0, _tray(3), _tray(2)))
        )

        assert [slot["slot_key"] for slot in slots] == [
            "elegoo_canvas:0:3",
            "elegoo_canvas:0:4",
            "elegoo_canvas:1:1",
            "elegoo_canvas:1:2",
        ]

    def test_leaves_out_a_unit_that_is_not_connected(self) -> None:
        slots = _slots(_canvas(_unit(0, _tray()), _unit(1, _tray(), connected=0)))

        assert [slot["slot_key"] for slot in slots] == ["elegoo_canvas:0:1"]

    @pytest.mark.parametrize(
        "described",
        [_canvas(), _canvas(_unit(0, _tray(), connected=0))],
        ids=["no-units", "disconnected"],
    )
    def test_no_connected_unit_is_no_station(self, described: object) -> None:
        assert elegoo_canvas_report(described) == NoStation()

    @pytest.mark.parametrize(
        "described",
        [
            pytest.param(None, id="nothing"),
            pytest.param([], id="list"),
            pytest.param({"Ack": 1}, id="refusal"),
            pytest.param({"canvas_list": {}}, id="units-not-a-list"),
            pytest.param(_canvas("unit"), id="unit-not-an-object"),
            pytest.param(_canvas(_unit("0", _tray())), id="textual-unit"),
            pytest.param(_canvas(_unit(-1, _tray())), id="negative-unit"),
            pytest.param(
                _canvas(_unit(0, _tray()), _unit(0, _tray())), id="repeated-unit"
            ),
            pytest.param(_canvas(_unit(0, _tray(), connected=2)), id="odd-connection"),
            pytest.param(_canvas(_unit(0, _tray(), connected=None)), id="no-word"),
            pytest.param(_canvas(_unit(0)), id="no-trays"),
            pytest.param(_canvas(_unit(0, tray_list=None)), id="trays-not-a-list"),
            pytest.param(_canvas(_unit(0, _tray(64))), id="tray-64"),
            pytest.param(_canvas(_unit(0, _tray(), _tray())), id="repeated-tray"),
            pytest.param(
                _canvas(*(_unit(n, *map(_tray, range(33))) for n in range(2))),
                id="too-many",
            ),
        ],
    )
    def test_an_unknown_layout_is_unread(self, described: object) -> None:
        assert elegoo_canvas_report(described) == StationUnread()


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Connection:
    """The questions pycentauri would carry, with a scripted answer."""

    pushed_canvas: object = None

    def __init__(self) -> None:
        self.answer: object = _canvas(_unit(0, _tray()))
        self.asked: list[int] = []
        self.may_answer = asyncio.Event()
        self.may_answer.set()

    async def _next(self, number: int) -> object:
        self.asked.append(number)
        await self.may_answer.wait()
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def wait_for_mainboard(self) -> str:
        return "SAMPLE-BOARD"

    async def _request(self, cmd: int, _data: object, _board: str, **_: Any) -> object:
        return SimpleNamespace(inner={"Cmd": cmd, "Data": await self._next(cmd)})

    async def _cc2_request(self, method: int, _params: object, **_: Any) -> object:
        return {"error_code": 0, "canvas_info": await self._next(method)}


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def connection() -> _Connection:
    return _Connection()


def _status(**raw: object) -> object:
    return SimpleNamespace(raw=raw)


_WITH_CANVAS = _status(AmsConnectStatus=1)


def _report(watch: CanvasWatch, status: object = _WITH_CANVAS) -> StationReport:
    return watch.status(status)[STATION_STATUS_KEY]


@pytest.mark.asyncio
class TestCanvasWatchCarbon1:
    @pytest.fixture
    def watch(self, connection: _Connection, clock: _Clock) -> CanvasWatch:
        return CanvasWatch(connection, clock, carbon_2=False)

    @pytest.mark.parametrize(
        "status",
        [_status(), _status(AmsConnectStatus="1"), SimpleNamespace(raw=None)],
        ids=["absent", "textual", "no-status"],
    )
    async def test_never_asks_a_printer_that_mentions_no_canvas(
        self, watch: CanvasWatch, connection: _Connection, status: object
    ) -> None:
        report = _report(watch, status)
        await watch.ask()

        assert (report, connection.asked) == (StationUnread(), [])

    async def test_a_printer_that_says_it_has_none_has_no_station(
        self, watch: CanvasWatch, connection: _Connection
    ) -> None:
        report = _report(watch, _status(AmsConnectStatus=0))
        await watch.ask()

        assert (report, connection.asked) == (NoStation(), [])

    async def test_the_answer_goes_with_the_next_status(
        self, watch: CanvasWatch, connection: _Connection
    ) -> None:
        assert watch.status(_WITH_CANVAS) == {}
        await watch.ask()

        assert isinstance(_report(watch), StationSlots)
        assert connection.asked == [324]

    async def test_asks_once_a_minute(
        self, watch: CanvasWatch, connection: _Connection, clock: _Clock
    ) -> None:
        watch.status(_WITH_CANVAS)
        await watch.ask()
        clock.now += 59.9
        await watch.ask()
        assert len(connection.asked) == 1

        clock.now += 0.1
        await watch.ask()

        assert len(connection.asked) == 2

    @pytest.mark.parametrize(
        "error",
        [RequestTimeoutError("no answer"), PrinterError("refused")],
        ids=["silence", "refusal"],
    )
    async def test_no_answer_makes_the_trays_unread(
        self,
        watch: CanvasWatch,
        connection: _Connection,
        clock: _Clock,
        error: Exception,
    ) -> None:
        watch.status(_WITH_CANVAS)
        await watch.ask()
        connection.answer = error
        clock.now += 60

        await watch.ask()

        assert _report(watch) == StationUnread()

    async def test_a_status_without_the_word_keeps_the_last_report(
        self, watch: CanvasWatch
    ) -> None:
        watch.status(_WITH_CANVAS)
        await watch.ask()

        assert isinstance(_report(watch, _status()), StationSlots)

    async def test_a_canvas_that_comes_back_is_asked_at_once(
        self, watch: CanvasWatch, connection: _Connection
    ) -> None:
        watch.status(_WITH_CANVAS)
        await watch.ask()
        assert _report(watch, _status(AmsConnectStatus=0)) == NoStation()

        watch.status(_WITH_CANVAS)
        await watch.ask()

        assert len(connection.asked) == 2
        assert isinstance(_report(watch), StationSlots)

    async def test_an_answer_after_the_canvas_left_does_not_bring_it_back(
        self, watch: CanvasWatch, connection: _Connection
    ) -> None:
        watch.status(_WITH_CANVAS)
        connection.may_answer.clear()
        question = asyncio.create_task(watch.ask())
        await asyncio.sleep(0)

        watch.status(_status(AmsConnectStatus=0))
        connection.may_answer.set()
        await question

        assert _report(watch, _status()) == NoStation()


@pytest.mark.asyncio
class TestCanvasWatchCarbon2:
    @pytest.fixture
    def watch(self, connection: _Connection, clock: _Clock) -> CanvasWatch:
        return CanvasWatch(connection, clock, carbon_2=True)

    async def test_asks_without_waiting_for_a_word(
        self, watch: CanvasWatch, connection: _Connection
    ) -> None:
        assert watch.status(_status()) == {}
        await watch.ask()

        assert connection.asked == [2005]
        assert isinstance(_report(watch), StationSlots)

    async def test_a_pushed_change_needs_no_question(
        self, watch: CanvasWatch, connection: _Connection
    ) -> None:
        await watch.ask()
        connection.pushed_canvas = _canvas(_unit(0, _tray(status=0)))

        report = _report(watch)

        assert isinstance(report, StationSlots)
        assert report.slots[0]["state"] == "empty"
        assert len(connection.asked) == 1

    async def test_an_earlier_push_does_not_undo_a_later_answer(
        self, watch: CanvasWatch, connection: _Connection, clock: _Clock
    ) -> None:
        connection.pushed_canvas = _canvas(_unit(0, _tray(status=0)))
        _report(watch)
        await watch.ask()

        report = _report(watch)

        assert isinstance(report, StationSlots)
        assert report.slots[0]["state"] == "loaded"

    async def test_an_answer_without_a_canvas_is_unread(
        self, watch: CanvasWatch, connection: _Connection
    ) -> None:
        connection.answer = None

        await watch.ask()

        assert _report(watch) == StationUnread()

    async def test_a_question_without_an_answer_keeps_what_was_pushed_meanwhile(
        self, watch: CanvasWatch, connection: _Connection
    ) -> None:
        connection.answer = RequestTimeoutError("no answer")
        connection.may_answer.clear()
        question = asyncio.create_task(watch.ask())
        await asyncio.sleep(0)

        connection.pushed_canvas = _canvas(_unit(0, _tray()))
        _report(watch)
        connection.may_answer.set()
        await question

        assert isinstance(_report(watch), StationSlots)
