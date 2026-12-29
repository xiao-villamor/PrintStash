"""Moonraker presets report the selected nozzle and verified optional sensors.

Sparse status frames must never attribute a parked tool's heat or extrusion
readiness to the active nozzle, including after a reconnect.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from typing import Any

import httpx
import pytest

from printstash_core.printers.material_stations import STATION_STATUS_KEY
from printstash_core.printers.models import (
    CHAMBER_HEATER,
    CHAMBER_SENSOR,
    MoonrakerConfig,
    TemperatureSnapshot,
)
from printstash_core.printers.moonraker import SUBSCRIPTIONS, MoonrakerClient

pytestmark = pytest.mark.asyncio

type Status = dict[str, Any]
_URL = "http://printer.local:7125"
_U1 = "snapmaker_u1"
_SV08 = "sovol_sv08"
_ZERO = "sovol_zero"
_CAVITY = "temperature_sensor cavity"
_MAX_HEATER = "heater_generic chamber_temp"
_ZERO_HEATER = "heater_generic chamber_heater"
_FAN = "fan_generic fan0"
_K2 = "creality_k2"
_K2_CHAMBER = "temperature_sensor chamber_temp"
_K2_FAN = "output_pin fan0"


class _Socket:
    def __init__(self, initial: Status, *updates: Status) -> None:
        self.sent: list[Status] = []
        self.frames: list[Status | OSError] = [
            {"id": 1, "result": {"status": initial}},
            *[
                {"method": "notify_status_update", "params": [delta]}
                for delta in updates
            ],
        ]

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def recv(self) -> str:
        frame = self.frames.pop(0)
        if isinstance(frame, OSError):
            raise frame
        return json.dumps(frame)

    async def ping(self) -> None:
        raise AssertionError("Unexpected ping")

    @asynccontextmanager
    async def connect(self, *args: object, **kwargs: object) -> AsyncGenerator[_Socket]:
        yield self


class _Printer:
    def __init__(self, *polls: Status) -> None:
        self.polls = list(polls)
        self.requests: list[httpx.URL] = []

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url)
        assert request.method == "GET"
        if request.url.path == "/server/spoolman/spool_id":
            return httpx.Response(200, json={"result": {"spool_id": 42}})
        if request.url.path == "/server/history/list":
            job = {
                "job_id": "00000A",
                "filename": "cube.gcode",
                "status": "in_progress",
                "start_time": 1_700_000_000,
            }
            return httpx.Response(200, json={"result": {"jobs": [job]}})
        if request.url.path == "/printer/objects/list":
            return httpx.Response(200, json={"result": {"objects": ["print_stats"]}})
        if request.url.path == "/server/database/item":
            return httpx.Response(404)
        assert request.url.path == "/printer/objects/query"
        return httpx.Response(200, json={"result": {"status": self.polls.pop(0)}})

    def client(
        self, variant: str | None, socket: _Socket | None = None
    ) -> MoonrakerClient:
        return MoonrakerClient(
            MoonrakerConfig(_URL, variant=variant),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(self.respond)
            ),
            websocket_connector=socket.connect if socket else None,
        )


async def _receive(client: MoonrakerClient, count: int) -> list[Status]:
    stop = asyncio.Event()
    frames: list[Status] = []

    async def collect(status: Status) -> None:
        status.pop(STATION_STATUS_KEY, None)
        frames.append(status)
        if len(frames) == count:
            stop.set()

    await client.subscribe_status(collect, stop_event=stop)
    return frames


async def _stream(
    variant: str | None, initial: Status, *updates: Status
) -> list[Status]:
    async with aclosing(
        _Printer().client(variant, _Socket(initial, *updates))
    ) as client:
        return await _receive(client, 1 + len(updates))


class TestQueryStatus:
    @pytest.mark.parametrize(
        ("variant", "extra"),
        [
            pytest.param(None, {}, id="generic"),
            pytest.param("elegoo_neptune4", {}, id="unrelated"),
            pytest.param(
                _U1,
                {
                    "extruder1": ["temperature", "target", "can_extrude"],
                    "extruder2": ["temperature", "target", "can_extrude"],
                    "extruder3": ["temperature", "target", "can_extrude"],
                    _CAVITY: ["temperature"],
                },
                id="u1",
            ),
            pytest.param(
                _SV08, {_MAX_HEATER: ["temperature"], _FAN: ["speed"]}, id="sv08"
            ),
            pytest.param(
                _ZERO, {_ZERO_HEATER: ["temperature"], _FAN: ["speed"]}, id="zero"
            ),
            pytest.param(
                _K2, {_K2_CHAMBER: ["temperature"], _K2_FAN: ["value"]}, id="k2"
            ),
            pytest.param("qidi", {}, id="qidi"),
            pytest.param("anycubic_rinkhals", {}, id="rinkhals"),
        ],
    )
    async def test_requests_scoped_objects(
        self, variant: str | None, extra: Status
    ) -> None:
        printer = _Printer({})
        socket = _Socket({"print_stats": {}})
        expected = {**SUBSCRIPTIONS, **extra}

        async with aclosing(printer.client(variant, socket)) as client:
            await client.query_status()
            await _receive(client, 1)

        assert printer.requests[0].path == "/printer/objects/query"
        assert dict(printer.requests[0].params) == {
            key: ",".join(fields or []) for key, fields in expected.items()
        }
        assert [message["method"] for message in socket.sent] == [
            "printer.objects.subscribe"
        ]
        assert socket.sent[0]["params"]["objects"] == expected
        assert expected["extruder"] == ["temperature", "target", "can_extrude"]
        assert "extruder" in socket.sent[0]["params"]["objects"]["toolhead"]
        assert not SUBSCRIPTIONS.keys() & {
            "extruder1",
            "extruder2",
            "extruder3",
            _CAVITY,
            _MAX_HEATER,
            _ZERO_HEATER,
            _FAN,
            _K2_CHAMBER,
            _K2_FAN,
        }

    @pytest.mark.parametrize(
        ("variant", "asked", "spool"),
        [
            pytest.param(None, ["/server/spoolman/spool_id"], 42, id="generic"),
            pytest.param("qidi", ["/server/spoolman/spool_id"], 42, id="qidi"),
            pytest.param(_K2, [], None, id="k2"),
        ],
    )
    async def test_asks_for_a_spool_unless_the_firmware_has_none(
        self, variant: str | None, asked: list[str], spool: int | None
    ) -> None:
        printer = _Printer({})

        async with aclosing(printer.client(variant)) as client:
            response = await client.query_status()

        assert [url.path for url in printer.requests[1:]] == asked
        (slot,) = response["result"]["status"]["material_slots"]
        assert slot["external_spool_id"] == spool

    async def test_reads_a_k2_without_its_named_objects_as_any_klipper(self) -> None:
        printer = _Printer({CHAMBER_SENSOR: {"temperature": 31}, "fan": {"speed": 0.4}})

        async with aclosing(printer.client(_K2)) as client:
            snapshot = await client.query_snapshot()

        assert snapshot.chamber == TemperatureSnapshot(31)
        assert snapshot.fan_speed == 0.4

    async def test_leaves_out_what_a_k2_does_not_report(self) -> None:
        printer = _Printer({"heater_bed": {"temperature": 25}})

        async with aclosing(printer.client(_K2)) as client:
            snapshot = await client.query_snapshot()

        assert snapshot.chamber is None
        assert snapshot.fan_speed is None

    @pytest.mark.parametrize(
        ("selected", "expected"),
        [
            pytest.param(
                "extruder", TemperatureSnapshot(21, 0, can_extrude=False), id="T0"
            ),
            pytest.param(
                "extruder1", TemperatureSnapshot(205, 210, can_extrude=True), id="T1"
            ),
            pytest.param(
                "extruder2", TemperatureSnapshot(232.5, 235, can_extrude=True), id="T2"
            ),
            pytest.param(
                "extruder3", TemperatureSnapshot(0, 0, can_extrude=False), id="T3"
            ),
        ],
    )
    async def test_reports_selected_nozzle(
        self, selected: str, expected: TemperatureSnapshot
    ) -> None:
        printer = _Printer(
            {
                "extruder": {"temperature": 21, "target": 0, "can_extrude": False},
                "extruder1": {"temperature": 205, "target": 210, "can_extrude": True},
                "extruder2": {"temperature": 232.5, "target": 235, "can_extrude": True},
                "extruder3": {"temperature": 0, "target": 0, "can_extrude": False},
                "toolhead": {"extruder": selected},
            }
        )

        async with aclosing(printer.client(_U1)) as client:
            snapshot = await client.query_snapshot()

        assert snapshot.active_extruder == selected
        assert snapshot.extruder == expected
        assert snapshot.temperatures["temperature_sensor nozzle T0"].temperature == 21
        assert snapshot.temperatures["temperature_sensor nozzle T1"].temperature == 205
        assert (
            snapshot.temperatures["temperature_sensor nozzle T2"].temperature == 232.5
        )
        assert snapshot.temperatures["temperature_sensor nozzle T3"].temperature == 0

    @pytest.mark.parametrize(
        ("variant", "alias", "canonical"),
        [
            pytest.param(_U1, _CAVITY, CHAMBER_SENSOR, id="cavity"),
            pytest.param(_SV08, _MAX_HEATER, CHAMBER_HEATER, id="sv08-max"),
            pytest.param(_ZERO, _ZERO_HEATER, CHAMBER_HEATER, id="zero"),
            pytest.param(_K2, _K2_CHAMBER, CHAMBER_SENSOR, id="k2"),
        ],
    )
    async def test_maps_variant_chamber(
        self, variant: str, alias: str, canonical: str
    ) -> None:
        printer = _Printer(
            {
                alias: {"temperature": 34.5, "target": 60},
                CHAMBER_SENSOR: {"temperature": False},
                CHAMBER_HEATER: {"temperature": "bad"},
            }
        )

        async with aclosing(printer.client(variant)) as client:
            snapshot = await client.query_snapshot()

        assert snapshot.chamber == TemperatureSnapshot(34.5)
        assert snapshot.temperatures[canonical] == snapshot.chamber

    async def test_preserves_unrelated_status(self) -> None:
        printer = _Printer(
            {
                "print_stats": {"state": "printing", "filename": "cube.gcode"},
                "toolhead": {"extruder": "extruder2"},
                "extruder2": {"temperature": 217},
                "display_status": {"message": "Hello"},
            }
        )

        async with aclosing(printer.client(_U1)) as client:
            response = await client.query_status()

        status = response["result"]["status"]
        assert status["extruder"]["temperature"] == 217
        assert status["print_stats"]["run_id"] == "00000A"
        assert status["material_slots"][0]["external_spool_id"] == 42
        assert status["display_status"] == {"message": "Hello"}
        assert [url.path for url in printer.requests] == [
            "/printer/objects/query",
            "/server/spoolman/spool_id",
            "/server/history/list",
        ]

    async def test_isolates_polls(self) -> None:
        printer = _Printer(
            {"toolhead": {"extruder": "extruder1"}, "extruder1": {"temperature": 210}},
            {"toolhead": {"extruder": "extruder1"}, "extruder": {"temperature": 25}},
            {"extruder1": {"temperature": 230}, "extruder": {"temperature": 24}},
        )

        async with aclosing(printer.client(_U1)) as client:
            first = await client.query_snapshot()
            second = await client.query_snapshot()
            third = await client.query_snapshot()

        assert first.extruder == TemperatureSnapshot(210)
        assert second.extruder is None or second.extruder.temperature is None
        assert third.extruder is None or third.extruder.temperature is None


class TestSubscribeStatus:
    async def test_follows_tool_switches(self) -> None:
        hot = {"temperature": 210, "target": 215, "can_extrude": True}
        cold = {"temperature": 20, "target": 0, "can_extrude": False}

        initial, parked, switch, active, position, back = await _stream(
            _U1,
            {"toolhead": {"extruder": "extruder2"}, "extruder": cold, "extruder2": hot},
            {"extruder": {"temperature": 22}},
            {"toolhead": {"extruder": "extruder"}},
            {"extruder": {"temperature": 0}},
            {"toolhead": {"position": [1, 2, 3]}, "extruder2": {"target": 225}},
            {"toolhead": {"extruder": "extruder2"}},
        )

        assert initial["extruder"] == hot
        assert parked["temperature_sensor nozzle T0"]["temperature"] == 22
        assert "extruder" not in parked
        assert switch["extruder"] == {**cold, "temperature": 22}
        assert active["extruder"] == {**cold, "temperature": 0}
        assert position["toolhead"] == {"position": [1, 2, 3]}
        assert "extruder" not in position
        assert back["extruder"] == {**hot, "target": 225}

    @pytest.mark.parametrize(
        ("variant", "alias", "canonical", "other"),
        [
            pytest.param(_U1, _CAVITY, CHAMBER_SENSOR, CHAMBER_HEATER, id="cavity"),
            pytest.param(
                _SV08, _MAX_HEATER, CHAMBER_HEATER, CHAMBER_SENSOR, id="sv08-max"
            ),
            pytest.param(
                _ZERO, _ZERO_HEATER, CHAMBER_HEATER, CHAMBER_SENSOR, id="zero"
            ),
            pytest.param(_K2, _K2_CHAMBER, CHAMBER_SENSOR, CHAMBER_HEATER, id="k2"),
        ],
    )
    async def test_prefers_canonical_chambers(
        self, variant: str, alias: str, canonical: str, other: str
    ) -> None:
        first, shadowed, lost, restored, both, fallback, cleared = await _stream(
            variant,
            {canonical: {"temperature": 0}, alias: {"temperature": 37}},
            {alias: {"temperature": 40}, "heater_bed": {"temperature": 51}},
            {canonical: {"temperature": None, "target": 50}},
            {other: {"temperature": 25}},
            {alias: {"temperature": 0}, canonical: {"target": 45}},
            {other: {"temperature": False}},
            {alias: {"temperature": "bad"}},
        )

        assert first[canonical] == {"temperature": 0}
        assert shadowed == {"heater_bed": {"temperature": 51}}
        assert lost[canonical] == {"temperature": 40, "target": 50}
        assert restored[canonical] == {"temperature": None}
        assert restored[other] == {"temperature": 25}
        assert both == {canonical: {"target": 45}}
        assert fallback[canonical] == {"temperature": 0}
        assert cleared[canonical] == {"temperature": None}

    @pytest.mark.parametrize(
        ("variant", "native", "field"),
        [
            pytest.param(_SV08, _FAN, "speed", id="sv08"),
            pytest.param(_ZERO, _FAN, "speed", id="zero"),
            pytest.param(_K2, _K2_FAN, "value", id="k2"),
        ],
    )
    async def test_maps_part_cooling(
        self, variant: str, native: str, field: str
    ) -> None:
        first, stopped, standard, parked, resumed, invalid, other = await _stream(
            variant,
            {native: {field: 0.6}, "fan_generic fan2": {"speed": 1}},
            {native: {field: 0}},
            {"fan": {"speed": 0.25}},
            {native: {field: 0.75}, "fan": {"rpm": 1900}},
            {"fan": {"speed": None}},
            {native: {field: 1.1}},
            {"fan_generic fan1": {"speed": 0.9}},
        )

        assert first["fan"] == {"speed": 0.6}
        assert stopped["fan"] == {"speed": 0}
        assert standard["fan"] == {"speed": 0.25}
        assert parked["fan"] == {"rpm": 1900}
        assert resumed["fan"] == {"speed": 0.75}
        assert invalid["fan"] == {"speed": None}
        assert "fan" not in other

    @pytest.mark.parametrize(
        ("variant", "foreign", "temperature"),
        [
            pytest.param(
                None,
                {_MAX_HEATER: {"temperature": 25}, _FAN: {"speed": 0.6}},
                22,
                id="generic",
            ),
            pytest.param(
                "elegoo_neptune4", {_CAVITY: {"temperature": 30}}, 22, id="unrelated"
            ),
            pytest.param(
                _U1,
                {_FAN: {"speed": 0.25}, _ZERO_HEATER: {"temperature": 30}},
                230,
                id="u1",
            ),
            pytest.param(_SV08, {_ZERO_HEATER: {"temperature": 45}}, 22, id="sv08"),
            pytest.param(_ZERO, {_MAX_HEATER: {"temperature": 40}}, 22, id="zero"),
            pytest.param(
                "qidi",
                {_K2_CHAMBER: {"temperature": 40}, _K2_FAN: {"value": 0.5}},
                22,
                id="qidi",
            ),
            pytest.param(
                _K2,
                {_MAX_HEATER: {"temperature": 40}, _FAN: {"speed": 0.5}},
                22,
                id="k2",
            ),
        ],
    )
    async def test_ignores_foreign_aliases(
        self, variant: str | None, foreign: Status, temperature: int
    ) -> None:
        update = {
            "extruder": {"temperature": 22},
            "extruder2": {"temperature": 230},
            "toolhead": {"extruder": "extruder2"},
        }

        first, second = await _stream(variant, foreign, update)

        assert first == foreign
        assert second["extruder"]["temperature"] == temperature

    async def test_isolates_live_state_from_polls(self) -> None:
        socket = _Socket(
            {"toolhead": {"extruder": "extruder1"}, "extruder1": {"temperature": 203}},
            {"extruder1": {"target": 215}},
        )
        printer = _Printer(
            {"toolhead": {"extruder": "extruder1"}, "extruder": {"temperature": 25}}
        )
        stop = asyncio.Event()
        frames: list[Status] = []

        async def collect(status: Status) -> None:
            status.pop(STATION_STATUS_KEY, None)
            frames.append(status)
            if len(frames) == 1:
                polled = await client.query_snapshot()
                assert polled.extruder is None or polled.extruder.temperature is None
            else:
                stop.set()

        async with aclosing(printer.client(_U1, socket)) as client:
            await client.subscribe_status(collect, stop_event=stop)

        assert frames[1]["extruder"] == {
            "temperature": 203,
            "target": 215,
            "can_extrude": None,
        }

    async def test_resets_subscription(self) -> None:
        socket = _Socket(
            {
                "toolhead": {"extruder": "extruder1"},
                "extruder1": {"temperature": 210},
                CHAMBER_SENSOR: {"temperature": 41},
            }
        )
        fresh = {"toolhead": {"extruder": "extruder1"}, _CAVITY: {"temperature": 27}}
        socket.frames.extend([OSError("reset"), {"id": 2, "result": {"status": fresh}}])
        stop = asyncio.Event()
        frames: list[Status] = []

        async def collect(status: Status) -> None:
            status.pop(STATION_STATUS_KEY, None)
            frames.append(status)
            if len(frames) == 2:
                stop.set()

        async with aclosing(_Printer().client(_U1, socket)) as client:
            await client.subscribe(collect, stop_event=stop)

        assert frames[0]["extruder"]["temperature"] == 210
        assert frames[1]["extruder"]["temperature"] is None
        assert frames[1][CHAMBER_SENSOR] == {"temperature": 27}

    async def test_forgets_the_selected_tool_when_klipper_restarts(self) -> None:
        socket = _Socket(
            {
                "toolhead": {"extruder": "extruder1"},
                "extruder1": {"temperature": 210},
            }
        )
        restarted = {"extruder1": {"temperature": 25}}
        socket.frames.extend(
            [
                {"method": "notify_klippy_disconnected"},
                {"method": "notify_klippy_ready"},
                {"id": 2, "result": {"status": restarted}},
            ]
        )
        stop = asyncio.Event()
        frames: list[Status] = []

        async def collect(status: Status) -> None:
            status.pop(STATION_STATUS_KEY, None)
            frames.append(status)
            if len(frames) == 2:
                stop.set()

        async with aclosing(_Printer().client(_U1, socket)) as client:
            await client.subscribe(collect, stop_event=stop)

        assert "extruder" not in frames[1]

    async def test_waits_for_selection(self) -> None:
        first, idle, chosen = await _stream(
            _U1,
            {"extruder": {"temperature": 25}, "extruder3": {"temperature": 230}},
            {"toolhead": {"position": [1, 2, 3]}, "extruder3": {"target": 235}},
            {"toolhead": {"extruder": "extruder3"}},
        )

        assert "extruder" not in first
        assert "extruder" not in idle
        assert chosen["extruder"] == {
            "temperature": 230,
            "target": 235,
            "can_extrude": None,
        }

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"toolhead": {"extruder": "extruder3"}}, id="missing-tool"),
            pytest.param({"toolhead": {"extruder": "extruder4"}}, id="unknown-tool"),
            pytest.param({"toolhead": {"extruder": None}}, id="deselected"),
            pytest.param({"toolhead": {"extruder": []}}, id="bad-selector"),
            pytest.param({"toolhead": None}, id="bad-toolhead"),
            pytest.param({"extruder1": None}, id="bad-nozzle"),
        ],
    )
    async def test_clears_unavailable_nozzle(self, change: Status) -> None:
        initial = {
            "toolhead": {"extruder": "extruder1"},
            "extruder1": {"temperature": 240, "target": 245, "can_extrude": True},
        }

        _, cleared, parked = await _stream(
            _U1, initial, change, {"extruder": {"temperature": 28}}
        )

        assert cleared["extruder"] == {
            "temperature": None,
            "target": None,
            "can_extrude": None,
        }
        assert "extruder" not in parked
        assert parked["temperature_sensor nozzle T0"]["temperature"] == 28

    async def test_rejects_malformed_fields(self) -> None:
        initial = {
            "toolhead": {"extruder": "extruder3"},
            "extruder3": {"temperature": 223, "target": 225, "can_extrude": True},
        }

        _, bad, missing, cold, partial = await _stream(
            _U1,
            initial,
            {"extruder3": {"temperature": False, "can_extrude": 1}},
            {"extruder3": {"target": "220", "temperature": float("inf")}},
            {"extruder3": {"temperature": 17, "target": 0, "can_extrude": False}},
            {"toolhead": {"extruder": "extruder2"}, "extruder2": {"temperature": 33}},
        )

        assert bad["extruder"] == {
            "temperature": None,
            "target": 225,
            "can_extrude": None,
        }
        assert missing["extruder"] == {
            "temperature": None,
            "target": None,
            "can_extrude": None,
        }
        assert missing["temperature_sensor nozzle T3"] == missing["extruder"]
        assert cold["extruder"] == {
            "temperature": 17,
            "target": 0,
            "can_extrude": False,
        }
        assert partial["extruder"] == {
            "temperature": 33,
            "target": None,
            "can_extrude": None,
        }

    async def test_recovers_from_malformed_initial_status(self) -> None:
        socket = _Socket(
            {},
            {"toolhead": {"extruder": "extruder2"}, "extruder2": {"temperature": 216}},
        )
        socket.frames[0] = {"id": 1, "result": {"status": ["bad"]}}

        async with aclosing(_Printer().client(_U1, socket)) as client:
            (recovered,) = await _receive(client, 1)

        assert recovered["extruder"]["temperature"] == 216
