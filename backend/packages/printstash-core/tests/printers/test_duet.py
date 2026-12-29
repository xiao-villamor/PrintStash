"""Duet polls must isolate credentials and report only supported SBC job evidence."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
import pytest

from printstash_core.printers.contracts import PrinterClient
from printstash_core.printers.duet import DuetClient, duet_address
from printstash_core.printers.models import (
    Capability,
    DuetConfig,
    PrinterSnapshot,
    ProviderCapabilities,
    ProviderError,
    TemperatureSnapshot,
)

BASE = "https://duet.test:8443"
PASSWORD = "fake-password"
KEY = "fictional-session-key"
IDLE = {"state": {"status": "idle", "machineMode": "FFF"}}


LAST = {
    "lastFileName": "0:/gcodes/parts/cube.gcode",
    "lastDuration": 90,
    "lastFileAborted": False,
    "lastFileCancelled": False,
    "lastFileSimulated": False,
}
ACTIVE = {
    "file": {
        "fileName": "0:/gcodes/private/part.gcode",
        "size": 8_000_000_000,
        "numLayers": 120,
        "filament": [1250],
    },
    "filePosition": 2_000_000_000,
    "duration": 62,
    "timesLeft": {"slicer": 121},
    "layer": 12,
    "rawExtrusion": 100.5,
}


class Wire:
    def __init__(self, model: object = IDLE) -> None:
        self.requests: list[httpx.Request] = []
        self.responses: dict[str, httpx.Response | BaseException] = {
            "/machine/connect": httpx.Response(200, json={"sessionKey": KEY}),
            "/machine/status": httpx.Response(200, json=model),
            "/machine/disconnect": httpx.Response(204),
        }

    def get(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses[request.url.path]
        if isinstance(response, BaseException):
            raise response
        return response

    def client(self, password: str | None = PASSWORD) -> DuetClient:
        return DuetClient.from_config(
            DuetConfig(BASE, password), transport=httpx.MockTransport(self.get)
        )


class TestDuetAddress:
    @pytest.mark.parametrize(
        "url",
        ["http://duet.local", "https://[::1]:8443/", "http://127.0.0.1:8080"],
        ids=["dns", "ipv6", "port"],
    )
    def test_accepts_origins(self, url: str) -> None:
        assert duet_address(url) == httpx.URL(url)

    @pytest.mark.parametrize(
        "url",
        [
            "duet.local",
            "ftp://duet",
            "http://",
            "http://duet:0",
            "http://duet:65536",
            "http://duet:bad",
            "http://user:secret@duet",
            "http://@duet",
            "http://duet/path",
            "http://duet/path/..",
            "http://duet?",
            "https://duet#",
            "http://duet\\host",
            "http://duet host",
            "http://duet,other",
            "http://...",
            "http://-",
            "http://bad..local",
            "http://duet%2fother",
            "http://duet\n",
        ],
        ids=[
            "bare",
            "scheme",
            "empty",
            "zero",
            "overflow",
            "bad-port",
            "secret",
            "userinfo",
            "path",
            "normalized",
            "query",
            "fragment",
            "slash",
            "space",
            "separator",
            "dots",
            "hyphen",
            "empty-label",
            "encoded",
            "control",
        ],
    )
    def test_rejects_unsafe_origins(self, url: str) -> None:
        with pytest.raises(ValueError, match="^duet_url_invalid$"):
            duet_address(url)


@pytest.mark.asyncio
class TestDuetClient:
    async def test_restricts_operations(self) -> None:
        wire = Wire()
        client: PrinterClient = wire.client()

        assert isinstance(client, PrinterClient)
        assert client.capabilities == ProviderCapabilities(
            frozenset({Capability.LIVE_STATUS})
        )
        with pytest.raises(ProviderError) as caught:
            await client.start("cube.gcode")
        assert caught.value.code == "operation_not_supported_for_provider"
        assert not wire.requests

    @pytest.mark.parametrize(
        "password,params",
        [(None, {}), ("fake-password +&?", {"password": "fake-password +&?"})],
        ids=["open", "protected"],
    )
    async def test_scopes_credentials(
        self,
        password: str | None,
        params: dict[str, str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        wire = Wire()
        caplog.set_level(logging.DEBUG)

        assert await wire.client(password).info() == {
            "result": {"provider": "duet", "state": "standby"}
        }

        connect, status, disconnect = wire.requests
        assert [
            (r.method, str(r.url.copy_with(query=None))) for r in wire.requests
        ] == [
            ("GET", BASE + "/machine/connect"),
            ("GET", BASE + "/machine/status"),
            ("GET", BASE + "/machine/disconnect"),
        ]
        assert dict(connect.url.params) == params
        assert "X-Session-Key" not in connect.headers
        assert (
            status.headers["X-Session-Key"]
            == disconnect.headers["X-Session-Key"]
            == KEY
        )
        assert status.url.query == disconnect.url.query == b""
        assert PASSWORD not in caplog.text
        assert KEY not in caplog.text

    async def test_publishes_snapshot(self) -> None:
        wire = Wire()
        received: list[PrinterSnapshot] = []
        stop = asyncio.Event()

        async def collect(snapshot: PrinterSnapshot) -> None:
            received.append(snapshot)
            stop.set()

        await wire.client().subscribe_snapshots(collect, stop_event=stop)

        assert [s.state for s in received] == ["standby"]
        assert wire.requests[-1].url.path == "/machine/disconnect"

    @pytest.mark.parametrize(
        "body",
        [
            b"bad",
            b"[]",
            b"{}",
            b'{"state":{"status":false}}',
            b'{"state":{"status":"future"}}',
            b'{"state":{"status":"idle","status":"idle"}}',
            b'{"state":{"status":"processing","machineMode":"CNC"}}',
            b'{"result":{"status":"idle"}}',
        ],
        ids=[
            "json",
            "array",
            "missing",
            "type",
            "unknown",
            "duplicate",
            "cnc",
            "standalone",
        ],
    )
    async def test_rejects_invalid_models(self, body: bytes) -> None:
        wire = Wire()
        wire.responses["/machine/status"] = httpx.Response(200, content=body)

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_snapshot()

        assert caught.value.code == "provider_invalid_response"
        assert wire.requests[-1].url.path == "/machine/disconnect"

    @pytest.mark.parametrize(
        "key",
        [None, True, "", " ", "unsafe\r\nheader", "☃", "z" * 4097],
        ids=["null", "bool", "empty", "space", "control", "unicode", "long"],
    )
    async def test_refuses_bad_keys(self, key: object) -> None:
        wire = Wire()
        wire.responses["/machine/connect"] = httpx.Response(
            200, json={"sessionKey": key}
        )

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_status()

        assert caught.value.code == "provider_invalid_response"
        assert len(wire.requests) == 1

    @pytest.mark.parametrize(
        "stage,code,expected",
        [
            ("connect", 403, "provider_authentication_failed"),
            ("connect", 404, "provider_endpoint_not_supported"),
            ("connect", 302, "provider_transport_error"),
            ("status", 307, "provider_transport_error"),
            ("status", 401, "provider_authentication_failed"),
            ("status", 503, "provider_transport_error"),
            ("disconnect", 308, "provider_transport_error"),
            ("disconnect", 200, "provider_invalid_response"),
        ],
        ids=[
            "password",
            "unsupported",
            "connect-redirect",
            "status-redirect",
            "key",
            "unavailable",
            "disconnect-redirect",
            "disconnect-body",
        ],
    )
    async def test_classifies_http_errors(
        self, stage: str, code: int, expected: str
    ) -> None:
        wire = Wire()
        wire.responses["/machine/" + stage] = httpx.Response(
            code,
            headers={"Location": "https://elsewhere.test/secret"},
            text=PASSWORD + KEY,
        )

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_status()

        assert caught.value.code == expected
        assert PASSWORD not in str(caught.value)
        assert KEY not in str(caught.value)
        assert [r.url.path for r in wire.requests] == {
            "connect": ["/machine/connect"],
            "status": list(wire.responses),
            "disconnect": list(wire.responses),
        }[stage]

    @pytest.mark.parametrize(
        "failure,expected",
        [
            (httpx.ReadTimeout(PASSWORD), "provider_timeout"),
            (httpx.ConnectError(KEY), "provider_transport_error"),
        ],
        ids=["timeout", "network"],
    )
    async def test_closes_failed_polls(
        self, failure: httpx.HTTPError, expected: str
    ) -> None:
        wire = Wire()
        wire.responses["/machine/status"] = failure
        wire.responses["/machine/disconnect"] = httpx.Response(403)

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_status()

        assert caught.value.code == expected
        assert wire.requests[-1].url.path == "/machine/disconnect"
        assert PASSWORD not in str(caught.value)
        assert KEY not in str(caught.value)

    async def test_reports_offline_board(self) -> None:
        wire = Wire({"state": {"status": "disconnected"}})

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_snapshot()

        assert caught.value.code == "provider_transport_error"
        assert wire.requests[-1].url.path == "/machine/disconnect"

    async def test_disconnects_on_cancellation(self) -> None:
        wire = Wire()
        wire.responses["/machine/status"] = asyncio.CancelledError()
        wire.responses["/machine/disconnect"] = httpx.ReadTimeout(KEY)

        with pytest.raises(asyncio.CancelledError):
            await wire.client().query_status()

        assert wire.requests[-1].url.path == "/machine/disconnect"

    async def test_rejects_bad_address_before_io(self) -> None:
        wire = Wire()
        client = DuetClient(BASE + "/admin", transport=httpx.MockTransport(wire.get))

        with pytest.raises(ProviderError) as caught:
            await client.info()

        assert caught.value.code == "provider_transport_error"
        assert not wire.requests


@pytest.mark.asyncio
class TestDuetSnapshot:
    @pytest.mark.parametrize(
        "native,expected",
        [
            ("processing", "printing"),
            ("pausing", "printing"),
            ("paused", "paused"),
            ("resuming", "paused"),
            ("held", "paused"),
            ("starting", "busy"),
            ("updating", "busy"),
            ("off", "attention"),
            ("halted", "attention"),
            ("cancelling", "busy"),
            ("simulating", "busy"),
            ("busy", "busy"),
            ("changingTool", "busy"),
            ("idle", "standby"),
        ],
        ids=lambda s: s,
    )
    async def test_maps_machine_state(self, native: str, expected: str) -> None:
        wire = Wire({"state": {"status": native}})

        snapshot = await wire.client().query_snapshot()

        assert snapshot.state == expected

    @pytest.mark.parametrize("native", ["processing", "paused"], ids=str)
    async def test_reads_active_job(self, native: str) -> None:
        wire = Wire(
            {
                "state": {"status": native, "displayMessage": PASSWORD},
                "job": {**LAST, **ACTIVE},
                "network": {"name": KEY},
            }
        )

        snapshot = await wire.client().query_snapshot()

        assert snapshot.filename == "part.gcode"
        assert snapshot.progress == 0.25
        assert snapshot.print.file_position == 2_000_000_000
        assert snapshot.print.file_size == 8_000_000_000
        assert snapshot.print.print_duration == 62
        assert snapshot.print.remaining_minutes == 3
        assert snapshot.print.external_current_layer == 12
        assert snapshot.print.external_total_layers == 120
        assert snapshot.print.filament_used is snapshot.print.slicer_filament_g is None
        assert "private" not in repr(snapshot.raw_payload)
        assert PASSWORD not in repr(snapshot.raw_payload)
        assert KEY not in repr(snapshot.raw_payload)

    @pytest.mark.parametrize(
        "times,minutes",
        [
            ({"slicer": 0, "filament": 120, "file": 500}, 0),
            ({"slicer": -1, "filament": 61, "file": 240}, 2),
            ({"file": 60}, 1),
            ({"toPause": 120}, None),
            ({"slicer": True, "file": "10"}, None),
            ([], None),
        ],
        ids=["zero", "filament", "file", "pause", "invalid", "shape"],
    )
    async def test_selects_eta(self, times: object, minutes: int | None) -> None:
        wire = Wire({"state": {"status": "processing"}, "job": {"timesLeft": times}})

        snapshot = await wire.client().query_snapshot()

        assert snapshot.print.remaining_minutes == minutes

    @pytest.mark.parametrize(
        "flags,expected",
        [
            ({}, "complete"),
            ({"lastFileCancelled": True}, "cancelled"),
            ({"lastFileAborted": True}, "error"),
        ],
        ids=["finished", "cancelled", "aborted"],
    )
    async def test_reports_last_outcome(
        self, flags: dict[str, bool], expected: str
    ) -> None:
        wire = Wire(
            {
                **IDLE,
                "job": {
                    **LAST,
                    **flags,
                    "filePosition": 1200,
                    "layer": 30,
                    "file": {"fileName": None, "size": 1200, "numLayers": 30},
                },
            }
        )

        snapshot = await wire.client().query_snapshot()

        assert snapshot.state == expected
        assert snapshot.filename == "cube.gcode"
        assert snapshot.print.print_duration == 90
        assert (
            snapshot.print.external_current_layer
            is snapshot.print.external_total_layers
            is None
        )
        assert snapshot.progress is None

    @pytest.mark.parametrize(
        ("then", "expected"),
        [
            pytest.param(
                [("cancelling", {}), ("idle", {**LAST, "lastFileCancelled": True})],
                [("printing", "cube.gcode"), ("cancelled", "cube.gcode")],
                id="cancelling",
            ),
            pytest.param(
                [("busy", LAST), ("busy", LAST), ("idle", LAST)],
                [("printing", "cube.gcode")] * 2 + [("complete", "cube.gcode")],
                id="closing-macro",
            ),
            pytest.param(
                [("idle", {**LAST, "lastFileName": "old.gcode"}), ("idle", LAST)],
                [("printing", "cube.gcode"), ("complete", "cube.gcode")],
                id="late-result",
            ),
            pytest.param(
                [("idle", {}), ("idle", {}), ("busy", {})],
                [("printing", "cube.gcode"), ("standby", None), ("busy", None)],
                id="no-result",
            ),
            pytest.param(
                [("halted", {}), ("idle", {})],
                [("attention", None), ("standby", None)],
                id="emergency-stop",
            ),
            pytest.param(
                [("simulating", {}), ("idle", {})],
                [("busy", None), ("standby", None)],
                id="simulation",
            ),
        ],
    )
    async def test_follows_a_print_to_its_result(self, then, expected) -> None:
        running = {"file": {"fileName": LAST["lastFileName"]}}
        wire = Wire({"state": {"status": "processing"}, "job": running})
        client = wire.client()
        await client.query_snapshot()

        seen = []
        for status, job in then:
            wire.responses["/machine/status"] = httpx.Response(
                200, json={"state": {"status": status}, "job": job}
            )
            snapshot = await client.query_snapshot()
            seen.append((snapshot.state, snapshot.filename))

        assert seen == expected

    async def test_reports_the_last_outcome_without_a_file_object(self) -> None:
        wire = Wire({**IDLE, "job": {**LAST, "file": None}})

        assert (await wire.client().query_snapshot()).state == "complete"

    @pytest.mark.parametrize(
        "job",
        [
            {},
            ACTIVE,
            {"lastFileName": "part.gcode"},
            {**LAST, "lastFileSimulated": True},
            {**LAST, "lastFileSimulated": None},
            {**LAST, "lastFileCancelled": 0},
            {**LAST, "lastFileAborted": "false"},
            {**LAST, "lastFileAborted": True, "lastFileCancelled": True},
            {**LAST, "lastDuration": None},
            {**LAST, "lastFileName": None},
            {**LAST, **ACTIVE},
            {**LAST, "duration": 12},
            {**LAST, "file": []},
        ],
        ids=[
            "empty",
            "stale",
            "name-only",
            "simulation",
            "unknown-simulation",
            "integer",
            "string",
            "conflict",
            "duration",
            "unnamed",
            "selected",
            "active-duration",
            "malformed-file",
        ],
    )
    async def test_requires_last_evidence(self, job: dict[str, Any]) -> None:
        wire = Wire({**IDLE, "job": job})

        snapshot = await wire.client().query_snapshot()

        assert snapshot.state == "standby"
        assert (
            snapshot.filename
            is snapshot.progress
            is snapshot.print.print_duration
            is None
        )

    @pytest.mark.parametrize(
        "name",
        [
            "0:/gcodes/../secret",
            "0:/gcodes/",
            "secret\\name",
            "a\nb",
            PASSWORD + ".g",
            KEY + ".g",
            123,
            " " * 10,
            "a" * 4097,
        ],
        ids=[
            "traversal",
            "dir",
            "backslash",
            "control",
            "password",
            "key",
            "type",
            "blank",
            "length",
        ],
    )
    async def test_protects_filenames(self, name: object) -> None:
        wire = Wire(
            {"state": {"status": "processing"}, "job": {"file": {"fileName": name}}}
        )

        snapshot = await wire.client().query_snapshot()

        assert snapshot.filename is None

    @pytest.mark.parametrize(
        "mapping",
        [
            {"bedHeaters": [2], "chamberHeaters": [1]},
            {"bedHeaterMapping": [[2]], "chamberHeaterMapping": [[1]]},
        ],
        ids=["flat", "grouped"],
    )
    async def test_maps_hardware(self, mapping: dict[str, Any]) -> None:
        wire = Wire(
            {
                "state": {"status": "processing", "currentTool": 4},
                "tools": [
                    {"number": 0, "heaters": [1], "fans": [0]},
                    {"number": 4, "heaters": [3], "fans": [1]},
                ],
                "heat": {
                    **mapping,
                    "heaters": [
                        None,
                        {"current": 33.1, "state": "off", "active": 50},
                        {"current": 59.5, "state": "active", "active": 60},
                        {
                            "current": 184.25,
                            "state": "standby",
                            "standby": 180,
                            "active": 215,
                        },
                    ],
                },
                "fans": [
                    {"actualValue": 1},
                    {"actualValue": 0.35, "requestedValue": 0.7},
                ],
                "move": {"speedFactor": 1.25},
            }
        )

        snapshot = await wire.client().query_snapshot()

        assert snapshot.bed == TemperatureSnapshot(59.5, 60)
        assert snapshot.extruder == TemperatureSnapshot(184.25, 180)
        assert snapshot.chamber == TemperatureSnapshot(33.1, 0)
        assert snapshot.fan_speed == 0.35
        assert snapshot.gcode_move.speed_factor == 1.25

    @pytest.mark.parametrize(
        "bad",
        [-1, True, "1", None, {}, [], 1.5, 2**64],
        ids=["negative", "bool", "text", "null", "object", "array", "fraction", "huge"],
    )
    async def test_omits_unreliable_fields(self, bad: object) -> None:
        wire = Wire(
            {
                "state": {"status": "processing", "currentTool": bad},
                "job": {
                    "duration": bad,
                    "layer": 8,
                    "filePosition": bad,
                    "file": {"fileName": "cube.g", "size": 4, "numLayers": 7},
                },
                "heat": {
                    "bedHeaters": [bad],
                    "heaters": [None, {"current": 50, "state": "active", "active": 55}],
                },
                "tools": [{"number": 1, "heaters": [1], "fans": [0]}],
                "fans": [{"actualValue": 0.8}],
                "move": {"speedFactor": False},
            }
        )

        snapshot = await wire.client().query_snapshot()

        assert snapshot.filename == "cube.g"
        assert snapshot.progress is snapshot.print.print_duration is None
        assert (
            snapshot.print.external_current_layer
            is snapshot.print.external_total_layers
            is None
        )
        assert snapshot.bed == snapshot.extruder == TemperatureSnapshot()
        assert snapshot.fan_speed is snapshot.gcode_move.speed_factor is None

    @pytest.mark.parametrize(
        "current,fan",
        [(-273.1, -1), (2000, 1.1), (True, True), ("35", "0.2"), ([], None)],
        ids=["disconnected", "fault", "bool", "text", "missing"],
    )
    async def test_skips_sensor_sentinels(self, current: object, fan: object) -> None:
        wire = Wire(
            {
                "state": {"status": "processing", "currentTool": 0},
                "job": {"filePosition": 0, "file": {"size": 100}, "duration": 0},
                "tools": [{"number": 0, "heaters": [0], "fans": [0]}],
                "heat": {
                    "heaters": [{"current": current, "state": "active", "active": 205}]
                },
                "fans": [{"actualValue": fan, "requestedValue": 0.6}],
            }
        )

        snapshot = await wire.client().query_snapshot()

        assert snapshot.extruder == TemperatureSnapshot(None, 205)
        assert snapshot.fan_speed is None
        assert snapshot.progress == snapshot.print.print_duration == 0
