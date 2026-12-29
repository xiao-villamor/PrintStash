"""Read the Canvas of an Elegoo Centauri Carbon over the connection already open.

Both models describe it the same way and differ in how they say it. A Carbon 1
answers command 324, and its status says whether a Canvas is connected: without
that word it is never asked, because its daemon can crash on a command its firmware
does not know. A Carbon 2 answers method 2005 and pushes the whole list by itself
after every change. Neither is asked more than once a minute.

Elegoo's SDK (elegoo-link) names the commands and the states of a tray: 0 empty, 1
preloaded, 2 loaded. The record of a tray outlives its spool, so an empty tray shows
none. A tray nobody ever set up has no temperatures and its names are not text.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pycentauri.client import PrinterError

from .material_stations import (
    STATION_STATUS_KEY,
    MaterialStation,
    NoStation,
    StationReport,
    StationSlots,
    StationUnread,
)
from .station_slots import (
    MAX_STATION_SLOTS,
    PresenceBasis,
    Slot,
    StationUnreadable,
    reported_color,
    reported_name,
)

_CARBON_CANVAS_COMMAND = 324
_CARBON_2_CANVAS_METHOD = 2005
_ASK_EVERY_S = 60.0
_ANSWER_WITHIN_S = 5.0

_STATES = {0: "empty", 1: "loaded", 2: "loaded"}
_UNREADABLE_CHARACTER = "\N{REPLACEMENT CHARACTER}"


def _name(value: object) -> str | None:
    name = reported_name(value)
    if name is None or not name.isprintable() or _UNREADABLE_CHARACTER in name:
        return None
    return name


def _contents(tray: Mapping[str, Any]) -> Slot:
    if tray.get("min_nozzle_temp") == 0 and tray.get("max_nozzle_temp") == 0:
        return {}
    material = _name(tray.get("filament_type"))
    return {
        "material_type": material,
        "material_brand": _name(tray.get("brand")) if material is not None else None,
        "color_hex": reported_color(tray.get("filament_color")),
    }


def _numbered(rows: object, key: str) -> dict[int, Mapping[str, Any]]:
    """Rows by their number. One without a valid number of its own proves nothing."""
    if not isinstance(rows, list):
        raise StationUnreadable("elegoo_canvas_list")
    numbered: dict[int, Mapping[str, Any]] = {}
    for row in rows:
        number = row.get(key) if isinstance(row, Mapping) else None
        if (
            type(number) is not int
            or not 0 <= number < MAX_STATION_SLOTS
            or number in numbered
        ):
            raise StationUnreadable("elegoo_canvas_number")
        numbered[number] = row
    return dict(sorted(numbered.items()))


def _connected(unit: Mapping[str, Any]) -> bool:
    connected = unit.get("connected")
    if not isinstance(connected, int) or connected not in (0, 1):
        raise StationUnreadable("elegoo_canvas_connection")
    return bool(connected)


def _slot(unit: int, number: int, tray: Mapping[str, Any]) -> Slot:
    status = tray.get("status")
    state = _STATES.get(status, "unknown") if type(status) is int else "unknown"
    slot: Slot = {
        "slot_key": f"{MaterialStation.ELEGOO_CANVAS.value}:{unit}:{number + 1}",
        "label": f"Canvas {unit + 1} slot {number + 1}",
        "state": state,
        "presence_basis": PresenceBasis.UNKNOWN.value,
    }
    return slot if state == "empty" else slot | _contents(tray)


def elegoo_canvas_report(described: object) -> StationReport:
    """What one description says about every tray of the connected units."""
    if not isinstance(described, Mapping):
        return StationUnread()
    try:
        units = {
            number: _numbered(unit.get("tray_list"), "tray_id")
            for number, unit in _numbered(
                described.get("canvas_list"), "canvas_id"
            ).items()
            if _connected(unit)
        }
    except StationUnreadable:
        return StationUnread()
    slots = tuple(
        _slot(unit, number, tray)
        for unit, trays in units.items()
        for number, tray in trays.items()
    )
    if not units:
        return NoStation()
    if not all(units.values()) or len(slots) > MAX_STATION_SLOTS:
        return StationUnread()
    return StationSlots(MaterialStation.ELEGOO_CANVAS, slots)


class CanvasWatch:
    """What one status connection knows about the Canvas, and when it asks.

    ``connection`` is the pycentauri printer that follows the status. A Carbon 2
    one keeps the description it last pushed as ``pushed_canvas``.
    """

    def __init__(
        self, connection: Any, clock: Callable[[], float], *, carbon_2: bool
    ) -> None:
        self._connection = connection
        self._clock = clock
        self._carbon_2 = carbon_2
        self._connected = carbon_2
        self._ask_at = 0.0
        self._pushed: object = None
        self._report: StationReport | None = None

    def status(self, status: object) -> dict[str, Any]:
        """The station to go with this status, or nothing until the first answer.

        A printer that mentions no Canvas leaves the trays of an earlier
        connection unread.
        """
        if self._carbon_2:
            self._hear_push(self._connection.pushed_canvas)
        else:
            self._hear_connection(getattr(status, "raw", None))
        if self._report is None:
            return {} if self._connected else {STATION_STATUS_KEY: StationUnread()}
        return {STATION_STATUS_KEY: self._report}

    async def ask(self) -> None:
        """Ask when it is time. The answer goes with the next status.

        What the printer says by itself meanwhile is newer than the question.
        """
        if not self._connected or self._clock() < self._ask_at:
            return
        self._ask_at = self._clock() + _ASK_EVERY_S
        before = self._report
        answer = await self._answer()
        if self._report is before:
            self._report = elegoo_canvas_report(answer)

    def _hear_connection(self, raw: object) -> None:
        said = raw.get("AmsConnectStatus") if isinstance(raw, Mapping) else None
        if not isinstance(said, int):
            return
        if said and not self._connected:
            self._ask_at = 0.0
        elif not said:
            self._report = NoStation()
        self._connected = bool(said)

    def _hear_push(self, pushed: object) -> None:
        if pushed is not None and pushed is not self._pushed:
            self._pushed = pushed
            self._report = elegoo_canvas_report(pushed)

    async def _answer(self) -> object:
        """The printer's description, or ``None`` when it gave none in time.

        pycentauri trips over a Carbon 2 result that is no object.
        """
        try:
            if self._carbon_2:
                result = await self._connection._cc2_request(
                    _CARBON_2_CANVAS_METHOD, {}, timeout=_ANSWER_WITHIN_S
                )
                return result.get("canvas_info")
            reply = await self._connection._request(
                _CARBON_CANVAS_COMMAND,
                {},
                await self._connection.wait_for_mainboard(),
                timeout=_ANSWER_WITHIN_S,
            )
        except PrinterError, AttributeError:
            return None
        return reply.inner.get("Data") if isinstance(reply.inner, Mapping) else None
