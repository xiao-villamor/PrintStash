"""RaiseTouch polls must keep credentials private and require explicit job outcomes."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest

from printstash_core.printers.models import (
    Capability,
    ProviderCapabilities,
    ProviderError,
    Raise3DConfig,
    TemperatureSnapshot,
)
from printstash_core.printers.raise3d import Raise3DClient, raise3d_address

BASE = "https://raise.test:10800"
PASSWORD = "123456"
SIGN = "ed416d3d02cf58efe4f65d3bbc8a4dc6"
TOKEN = "fake-token+&?"
LOGIN = "/v1/login"
STATUS = "/v1/printer/runningstatus"
JOB = "/v1/job/currentjob"
BASIC = "/v1/printer/basic"
LEFT = "/v1/printer/nozzle1"
RIGHT = "/v1/printer/nozzle2"


class Wire:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.faults: dict[str, list[httpx.Response | BaseException]] = {}
        self.data: dict[str, dict[str, Any]] = {
            LOGIN: {"token": TOKEN},
            STATUS: {"running_status": "running"},
            JOB: {
                "job_status": "running",
                "file_name": "Local/demo.gcode",
                "job_id": "TESTSERIAL01_TESTSERIAL02_demo",
            },
            BASIC: {},
            LEFT: {},
            RIGHT: {},
        }

    def get(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if faults := self.faults.get(request.url.path):
            fault = faults.pop(0)
            if isinstance(fault, BaseException):
                raise fault
            return fault
        return httpx.Response(
            200, json={"status": 1, "data": self.data[request.url.path]}
        )

    def client(self) -> Raise3DClient:
        return Raise3DClient.from_config(
            Raise3DConfig(BASE, PASSWORD),
            timeout=3.0,
            transport=httpx.MockTransport(self.get),
        )


class TestRaise3DAddress:
    @pytest.mark.parametrize(
        "origin", ["http://printer.local:10800", "https://[::1]:8443/", BASE]
    )
    def test_accepts_origins(self, origin: str) -> None:
        assert raise3d_address(origin) == httpx.URL(origin)

    @pytest.mark.parametrize(
        "url",
        [
            "printer.local",
            "ftp://printer",
            "http://",
            "http://printer:0",
            "http://printer:65536",
            "http://user:fake@printer",
            BASE + "/v1",
            BASE + "/path/..",
            BASE + "?token=fake",
            BASE + "#",
            "http://bad host",
        ],
    )
    def test_rejects_unsafe_urls(self, url: str) -> None:
        with pytest.raises(ValueError, match="^raise3d_url_invalid$"):
            raise3d_address(url)


@pytest.mark.asyncio
class TestRaise3DClient:
    async def test_signs_login(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(
            "printstash_core.printers.raise3d.time_ns", lambda: 1503477369615000000
        )
        wire = Wire()
        caplog.set_level(logging.DEBUG)

        snapshot = await wire.client().query_snapshot()

        assert snapshot.state == "printing"
        login, *reads = wire.requests
        assert [
            (r.method, str(r.url.copy_with(query=None))) for r in wire.requests
        ] == [("GET", BASE + path) for path in (LOGIN, STATUS, JOB, BASIC, LEFT, RIGHT)]
        assert dict(login.url.params) == {"sign": SIGN, "timestamp": "1503477369615"}
        assert [dict(r.url.params) for r in reads] == [{"token": TOKEN}] * 5
        assert login.extensions["timeout"] == httpx.Timeout(3).as_dict()
        assert BASE not in caplog.text
        assert SIGN not in caplog.text
        assert TOKEN not in caplog.text
        assert PASSWORD not in caplog.text

    async def test_answers_without_a_model(self) -> None:
        wire = Wire()

        assert await wire.client().model_code() is None

        assert wire.requests

    async def test_distinguishes_nozzles(self) -> None:
        wire = Wire()
        wire.data[LEFT].update(
            nozzle_cur_temp=182.5, nozzle_tar_temp=185, flow_cur_rate=100
        )
        wire.data[RIGHT].update(nozzle_cur_temp=27, nozzle_tar_temp=0)
        wire.data[BASIC].update(
            heatbed_cur_temp=51,
            heatbed_tar_temp=55,
            fan_cur_speed=20,
            feed_cur_rate=150,
        )

        snapshot = await wire.client().query_snapshot()

        assert (
            snapshot.extruder
            == snapshot.temperatures["temperature_sensor nozzle T0"]
            == TemperatureSnapshot(182.5, 185)
        )
        assert snapshot.temperatures[
            "temperature_sensor nozzle T1"
        ] == TemperatureSnapshot(27, 0)
        assert snapshot.active_extruder is None
        assert snapshot.bed == TemperatureSnapshot(51, 55)
        assert snapshot.fan_speed == 0.2
        assert snapshot.gcode_move.speed_factor == 1.5
        assert snapshot.print.filament_used is snapshot.print.slicer_filament_g is None

    async def test_anonymizes_run(self) -> None:
        wire = Wire()
        wire.data[JOB].update(serial_number="OTHER-SERIAL", raw_token=TOKEN)
        client = wire.client()

        first = await client.query_snapshot()
        repeat = await client.query_snapshot()
        wire.data[JOB]["job_id"] = "TESTSERIAL01_TESTSERIAL02_next"
        second = await client.query_snapshot()

        assert first.print.run_id
        assert first.print.run_id == repeat.print.run_id != second.print.run_id
        assert "TESTSERIAL" not in repr(first.to_legacy_payload())
        assert "OTHER-SERIAL" not in repr(first)
        assert TOKEN not in repr(first)

    @pytest.mark.parametrize(
        ("percent", "progress"),
        [
            (0, 0),
            (0.25, 0.0025),
            (1, 0.01),
            (100, 1),
            (-1, None),
            (101, None),
            (True, None),
            ("50", None),
            (None, None),
        ],
    )
    async def test_normalizes_percent(
        self, percent: object, progress: float | None
    ) -> None:
        wire = Wire()
        wire.data[JOB].update(
            print_progress=percent,
            printed_time=0,
            total_time=61,
            printed_layer=1,
            total_layer=2,
        )

        snapshot = await wire.client().query_snapshot()

        assert snapshot.progress == progress
        assert snapshot.print.total_duration == 0
        assert snapshot.print.remaining_minutes == 2
        assert snapshot.print.external_current_layer == 1
        assert snapshot.print.external_total_layers == 2

    @pytest.mark.parametrize(
        ("machine", "job", "expected", "filename"),
        [
            ("running", "running", "printing", "demo.gcode"),
            ("paused", "paused", "paused", "demo.gcode"),
            ("completed", "completed", "complete", "demo.gcode"),
            ("idle", "completed", "complete", "demo.gcode"),
            ("idle", "stopped", "cancelled", "demo.gcode"),
            ("completed", "stopped", "cancelled", "demo.gcode"),
            ("idle", None, "standby", None),
            ("completed", None, "standby", None),
            ("completed", "running", "standby", None),
            ("idle", "paused", "standby", None),
            ("busy", "completed", "busy", None),
            ("error", "completed", "attention", None),
            ("running", "completed", "printing", None),
            ("paused", "stopped", "paused", None),
        ],
    )
    async def test_requires_job_outcome(
        self, machine: str, job: str | None, expected: str, filename: str | None
    ) -> None:
        wire = Wire()
        wire.data[STATUS]["running_status"] = machine
        wire.data[JOB].update(job_status=job, print_progress=100, printed_time=42)

        snapshot = await wire.client().query_snapshot()

        assert snapshot.state == expected
        assert snapshot.filename == filename
        assert (snapshot.progress is None) == (filename is None)
        assert (snapshot.print.total_duration is None) == (filename is None)
        assert bool(snapshot.print.run_id) == bool(filename)

    async def test_names_a_print_while_it_stops(self) -> None:
        wire = Wire()
        client = wire.client()
        first = await client.query_snapshot()

        wire.data[STATUS]["running_status"] = "busy"
        wire.data[JOB]["job_status"] = "stopped"
        stopping = await client.query_snapshot()
        wire.data[STATUS]["running_status"] = "idle"
        wire.data[JOB].clear()
        await client.query_snapshot()
        wire.data[STATUS]["running_status"] = "busy"
        later = await client.query_snapshot()

        assert first.filename is not None
        assert (stopping.state, stopping.filename, stopping.print.run_id) == (
            "busy",
            first.filename,
            first.print.run_id,
        )
        assert (later.state, later.filename, later.print.run_id) == ("busy", None, None)

    async def test_handles_single_nozzle(self) -> None:
        wire = Wire()
        wire.data[LEFT].update(nozzle_cur_temp=25)
        wire.faults[RIGHT] = [
            httpx.Response(
                200,
                json={"status": 0, "error": {"code": 404, "msg": "no right nozzle"}},
            )
        ]

        snapshot = await wire.client().query_snapshot()

        assert snapshot.extruder == TemperatureSnapshot(25, None)
        assert (
            snapshot.temperatures["temperature_sensor nozzle T1"]
            == TemperatureSnapshot()
        )

    @pytest.mark.parametrize(
        "bad",
        [None, True, 2**31, "1", 1.5, -1, []],
        ids=["missing", "bool", "huge", "text", "fraction", "negative", "list"],
    )
    async def test_drops_bad_telemetry(self, bad: object) -> None:
        wire = Wire()
        wire.data[JOB].update(
            printed_time=bad, total_time=100, printed_layer=7, total_layer=6
        )
        wire.data[BASIC].update(
            heatbed_cur_temp="50",
            heatbed_tar_temp=True,
            fan_cur_speed=101,
            feed_cur_rate=351,
        )
        wire.data[LEFT].update(nozzle_cur_temp=-273.1, nozzle_tar_temp=2000)

        snapshot = await wire.client().query_snapshot()

        assert snapshot.print.total_duration is snapshot.print.remaining_minutes is None
        assert (
            snapshot.print.external_current_layer
            is snapshot.print.external_total_layers
            is None
        )
        assert snapshot.extruder == snapshot.bed == TemperatureSnapshot()
        assert snapshot.fan_speed is snapshot.gcode_move.speed_factor is None

    @pytest.mark.parametrize(
        "bad",
        [None, "", " ", "s\nx", 123, "x" * 4097],
        ids=["null", "empty", "blank", "control", "type", "long"],
    )
    async def test_omits_invalid_ids(self, bad: object) -> None:
        wire = Wire()
        wire.data[JOB]["job_id"] = bad

        snapshot = await wire.client().query_snapshot()

        assert snapshot.print.run_id is None

    @pytest.mark.parametrize(
        "name",
        [
            PASSWORD + ".gcode",
            TOKEN + ".gcode",
            SIGN + ".gcode",
            "Local/TESTSERIAL01.gcode",
            "TESTSERIAL02.gcode",
            "Local/testserial01.gcode",
            "https://private.test/demo.gcode",
            "../bad.gcode",
            "Local/back\\slash",
            "Local/.",
            "Local/",
            "  ",
            "control\nchar",
            "x" * 4097,
            42,
        ],
        ids=[
            "password",
            "token",
            "signature",
            "serial",
            "serial2",
            "serial-case",
            "url",
            "traversal",
            "backslash",
            "dot",
            "directory",
            "blank",
            "control",
            "length",
            "type",
        ],
    )
    async def test_omits_sensitive_filenames(self, name: object) -> None:
        wire = Wire()
        wire.data[JOB]["file_name"] = name

        snapshot = await wire.client().query_snapshot()

        assert snapshot.filename is None

    async def test_scopes_token_to_config(self) -> None:
        wire = Wire()
        client = wire.client()
        await client.query_snapshot()
        client.config = Raise3DConfig("https://replacement.test", "other-test-password")
        wire.data[LOGIN]["token"] = "new-test-token"

        await client.query_snapshot()

        changed = [r for r in wire.requests if r.url.host == "replacement.test"]
        assert changed[0].url.path == LOGIN
        assert [r.url.params.get("token") for r in changed[1:]] == [
            "new-test-token"
        ] * 5

    @pytest.mark.parametrize(
        "expired",
        [
            httpx.Response(200, json={"status": 0, "error": {"code": 401}}),
            httpx.Response(401),
        ],
        ids=["api", "http"],
    )
    async def test_refreshes_mid_poll(self, expired: httpx.Response) -> None:
        wire = Wire()
        client = wire.client()
        first = await client.query_snapshot()
        wire.data[LOGIN]["token"] = "replacement"
        wire.faults[BASIC] = [expired]

        second = await client.query_snapshot()
        third = await client.query_snapshot()

        assert first.print == second.print == third.print
        assert [
            r.url.params.get("token") for r in wire.requests if r.url.path == BASIC
        ] == [TOKEN, TOKEN, "replacement", "replacement"]
        assert sum(r.url.path == LOGIN for r in wire.requests) == 2

    async def test_bounds_retry(self) -> None:
        wire = Wire()
        wire.faults[STATUS] = [httpx.Response(401) for _ in range(3)]

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_status()

        assert caught.value.code == "provider_authentication_failed"
        assert [r.url.path for r in wire.requests] == [LOGIN, STATUS, LOGIN, STATUS]

    async def test_rejects_control(self) -> None:
        wire = Wire()
        client = wire.client()

        with pytest.raises(ProviderError) as caught:
            await client.pause()

        assert client.capabilities == ProviderCapabilities(
            frozenset({Capability.LIVE_STATUS})
        )
        assert caught.value.code == "operation_not_supported_for_provider"
        assert not wire.requests

    async def test_rejects_bad_origin_before_io(self) -> None:
        wire = Wire()
        client = Raise3DClient(
            BASE + "/v1", password=PASSWORD, transport=httpx.MockTransport(wire.get)
        )

        with pytest.raises(ProviderError) as caught:
            await client.query_status()

        assert caught.value.code == "provider_transport_error"
        assert not wire.requests

    @pytest.mark.parametrize(
        ("fault", "expected"),
        [
            (httpx.ReadTimeout(BASE + SIGN), "provider_timeout"),
            (httpx.ConnectError(BASE + TOKEN), "provider_transport_error"),
            (
                httpx.Response(302, headers={"location": BASE + SIGN}),
                "provider_transport_error",
            ),
            (httpx.Response(403, text=PASSWORD), "provider_authentication_failed"),
            (httpx.Response(404), "provider_endpoint_not_supported"),
            (httpx.Response(500, text=BASE), "provider_transport_error"),
            (
                httpx.Response(
                    200, json={"status": 0, "error": {"code": 503, "msg": TOKEN}}
                ),
                "provider_transport_error",
            ),
            (
                httpx.Response(
                    200, json={"status": 0, "error": {"code": 10000, "msg": SIGN}}
                ),
                "provider_authentication_failed",
            ),
            (httpx.Response(401), "provider_authentication_failed"),
            (httpx.Response(204), "provider_invalid_response"),
        ],
        ids=[
            "timeout",
            "network",
            "redirect",
            "forbidden",
            "missing",
            "server",
            "no-service",
            "bad-password",
            "login-denied",
            "empty-login",
        ],
    )
    async def test_redacts_failures(
        self,
        fault: httpx.Response | BaseException,
        expected: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        wire = Wire()
        wire.faults[LOGIN] = [fault]
        caplog.set_level(logging.DEBUG)

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_status()

        assert caught.value.code == expected
        assert [r.url.path for r in wire.requests] == [LOGIN]
        visible = repr(caught.value) + repr(vars(caught.value)) + caplog.text
        assert BASE not in visible
        assert TOKEN not in visible
        assert PASSWORD not in visible
        assert SIGN not in visible

    @pytest.mark.parametrize(
        "body",
        [
            b"not-json",
            b"[]",
            b'{"status":1,"data":[]}',
            b'{"status":true,"data":{"running_status":"idle"}}',
            b'{"status":1,"data":{"running_status":"idle","running_status":"running"}}',
            b'{"status":0}',
            b'{"status":0,"error":{"code":true}}',
            b'{"status":1,"data":{}}',
            b'{"status":1,"data":{"running_status":"new"}}',
            b'{"status":1,"data":{"running_status":"idle"},"error":{"code":401}}',
        ],
        ids=[
            "syntax",
            "array",
            "data",
            "boolean",
            "duplicate",
            "missing-error",
            "bad-code",
            "missing-state",
            "unknown",
            "conflict",
        ],
    )
    async def test_rejects_invalid_response(self, body: bytes) -> None:
        wire = Wire()
        wire.faults[STATUS] = [httpx.Response(200, content=body)]

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_snapshot()

        assert caught.value.code == "provider_invalid_response"

    @pytest.mark.parametrize(
        "token",
        [None, "", "a b", "a\nb", 1, [], "x" * 4097],
        ids=["null", "empty", "space", "control", "int", "array", "length"],
    )
    async def test_rejects_bad_tokens(self, token: object) -> None:
        wire = Wire()
        wire.data[LOGIN]["token"] = token

        with pytest.raises(ProviderError) as caught:
            await wire.client().query_status()

        assert caught.value.code == "provider_invalid_response"
        assert [r.url.path for r in wire.requests] == [LOGIN]
