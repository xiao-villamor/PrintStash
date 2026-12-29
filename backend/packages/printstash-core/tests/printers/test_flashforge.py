"""Flashforge polls must not expose credentials or invent print outcomes.

A single /detail response drives live telemetry and job reconciliation. Exercise
the public client with a closed transport so no test can reach a printer.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from printstash_core.printers.contracts import PrinterClient
from printstash_core.printers.flashforge import (
    FLASHFORGE_CAPABILITIES,
    FlashForgeClient,
)
from printstash_core.printers.models import (
    Capability,
    FlashForgeConfig,
    PrinterSnapshot,
    PrintSnapshot,
    ProviderCapabilities,
    ProviderError,
    TemperatureSnapshot,
)

BASE = "http://printer.test:8898"
SERIAL = "fake-serial"
CODE = "fake-code"
CONFIG = FlashForgeConfig(BASE + "/", SERIAL, CODE)
PRINTING = {
    "status": "printing",
    "printFileName": "cube.3mf",
    "printProgress": 0.25,
    "printDuration": 120,
    "estimatedTime": 60.5,
    "printLayer": 10,
    "targetPrintLayer": 40,
    "platTemp": 59.5,
    "platTargetTemp": 60,
    "rightTemp": 218.5,
    "rightTargetTemp": 220,
    "coolingFanSpeed": 50,
}


def reply(**detail: object) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "message": "Success", "detail": detail})


def responding(response: httpx.Response) -> FlashForgeClient:
    return FlashForgeClient(
        BASE,
        serial=SERIAL,
        check_code=CODE,
        transport=httpx.MockTransport(lambda _: response),
    )


def no_io(request: httpx.Request) -> httpx.Response:
    pytest.fail("Unexpected printer traffic")


class TestFlashForgeClient:
    def test_declares_status_only(self) -> None:
        client: PrinterClient = FlashForgeClient.from_config(CONFIG)

        assert isinstance(client, PrinterClient)
        assert client.capabilities is FLASHFORGE_CAPABILITIES
        assert client.capabilities == ProviderCapabilities(
            frozenset({Capability.LIVE_STATUS})
        )

    @pytest.mark.asyncio
    async def test_posts_only_detail(self) -> None:
        requests: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return reply(status="ready")

        client = FlashForgeClient.from_config(
            CONFIG, transport=httpx.MockTransport(record)
        )

        await client.query_status()

        (request,) = requests
        assert (request.method, str(request.url)) == ("POST", BASE + "/detail")
        assert request.headers["content-type"] == "application/json"
        assert json.loads(request.content) == {
            "serialNumber": SERIAL,
            "checkCode": CODE,
        }
        assert SERIAL not in str(request.headers)
        assert CODE not in str(request.headers)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "address",
        [
            "ftp://printer.test",
            "printer.test",
            "http://",
            "http://printer.test:65536",
            "http://printer.test:0",
            "http://printer.test:-1",
            "http://printer.test:bad",
            "http://fake-code@printer.test",
            BASE + "/control",
            BASE + "/control/..",
            "http://bad..printer:8898",
            BASE + "?checkCode=fake-code",
            BASE + "#fragment",
        ],
    )
    async def test_rejects_bad_addresses(self, address: str) -> None:
        client = FlashForgeClient(
            address,
            serial=SERIAL,
            check_code=CODE,
            transport=httpx.MockTransport(no_io),
        )

        with pytest.raises(ProviderError) as caught:
            await client.query_status()

        assert caught.value.code == "provider_transport_error"
        assert CODE not in str(caught.value)

    @pytest.mark.asyncio
    async def test_refuses_redirects(self) -> None:
        destinations: list[str] = []

        def redirect(request: httpx.Request) -> httpx.Response:
            destinations.append(str(request.url))
            return httpx.Response(307, headers={"Location": "http://other.test/detail"})

        def factory(**kwargs: Any) -> httpx.AsyncClient:
            kwargs["follow_redirects"] = True
            return httpx.AsyncClient(**kwargs)

        client = FlashForgeClient.from_config(
            CONFIG, transport=httpx.MockTransport(redirect), http_client_factory=factory
        )

        with pytest.raises(ProviderError) as caught:
            await client.query_status()

        assert caught.value.code == "provider_transport_error"
        assert destinations == [BASE + "/detail"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fault", "expected"),
        [
            pytest.param(httpx.ReadTimeout(CODE), "provider_timeout", id="timeout"),
            pytest.param(
                httpx.ConnectError(SERIAL), "provider_transport_error", id="connect"
            ),
            pytest.param(
                httpx.Response(401), "provider_authentication_failed", id="unauthorized"
            ),
            pytest.param(
                httpx.Response(403), "provider_authentication_failed", id="forbidden"
            ),
            pytest.param(
                httpx.Response(404), "provider_endpoint_not_supported", id="missing"
            ),
            pytest.param(
                httpx.Response(503, text=CODE), "provider_transport_error", id="offline"
            ),
            pytest.param(
                httpx.Response(
                    200, json={"code": 1, "message": CODE, "detail": PRINTING}
                ),
                "provider_authentication_failed",
                id="credentials",
            ),
            pytest.param(
                httpx.Response(200, json={"code": -2, "message": SERIAL}),
                "provider_endpoint_not_supported",
                id="lan-disabled",
            ),
            pytest.param(
                httpx.Response(200, json={"code": -1, "message": CODE}),
                "provider_error",
                id="refused",
            ),
        ],
    )
    async def test_classifies_failures_privately(
        self, fault: httpx.Response | httpx.HTTPError, expected: str
    ) -> None:
        def fail(request: httpx.Request) -> httpx.Response:
            if isinstance(fault, httpx.HTTPError):
                raise fault
            return fault

        client = FlashForgeClient.from_config(
            CONFIG, transport=httpx.MockTransport(fail)
        )

        with pytest.raises(ProviderError) as caught:
            await client.query_status()

        assert caught.value.code == expected
        assert CODE not in str(caught.value)
        assert SERIAL not in str(caught.value)
        assert caught.value.__cause__ is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            pytest.param(b"fake-code", id="not-json"),
            pytest.param(b"[]", id="array"),
            pytest.param(b'{"detail":{"status":"completed"}}', id="missing-code"),
            pytest.param(
                b'{"code":false,"detail":{"status":"completed"}}', id="boolean"
            ),
            pytest.param(b'{"code":"0","detail":{"status":"completed"}}', id="string"),
            pytest.param(
                b'{"code":1,"code":0,"detail":{"status":"completed"}}',
                id="ambiguous-result",
            ),
            pytest.param(
                b'{"code":0,"detail":{"status":"error","status":"completed"}}',
                id="ambiguous-state",
            ),
            pytest.param(b'{"code":0}', id="missing-detail"),
            pytest.param(b'{"code":0,"detail":[]}', id="detail-array"),
            pytest.param(b'{"code":0,"detail":{}}', id="missing-status"),
            pytest.param(b'{"code":0,"detail":{"status":[]}}', id="non-text"),
            pytest.param(b'{"code":0,"detail":{"status":""}}', id="empty"),
        ],
    )
    async def test_rejects_invalid_replies(self, body: bytes) -> None:
        client = responding(httpx.Response(200, content=body))

        with pytest.raises(ProviderError) as caught:
            await client.query_snapshot()

        assert caught.value.code == "provider_invalid_response"
        assert CODE not in str(caught.value)

    @pytest.mark.asyncio
    async def test_reports_only_safe_info(self) -> None:
        client = responding(
            reply(status="ready", flashRegisterCode=CODE, serialNumber=SERIAL)
        )

        info = await client.info()

        assert info == {"result": {"provider": "flashforge", "state": "standby"}}

    @pytest.mark.asyncio
    async def test_normalizes_measurements(self) -> None:
        client = responding(
            reply(
                **PRINTING,
                jobId="42",
                estimatedRightWeight=25,
                leftTemp=0,
                chamberTemp=0,
                checkCode=CODE,
                serialNumber=SERIAL,
            )
        )

        snapshot = await client.query_snapshot()

        assert snapshot.print == PrintSnapshot(
            state="printing",
            filename="cube.3mf",
            progress=0.25,
            print_duration=120,
            remaining_minutes=2,
            slicer_filament_g=25,
            external_current_layer=10,
            external_total_layers=40,
        )
        assert snapshot.temperatures == {
            "heater_bed": TemperatureSnapshot(59.5, 60),
            "extruder": TemperatureSnapshot(218.5, 220),
        }
        assert snapshot.fan_speed == 0.5
        assert CODE not in str(snapshot.raw_payload)
        assert SERIAL not in str(snapshot.raw_payload)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("native", "expected"),
        [
            ("printing", "printing"),
            ("heating", "printing"),
            ("pausing", "printing"),
            ("pause", "paused"),
            ("paused", "paused"),
            ("ready", "standby"),
            ("error", "attention"),
            ("completed", "complete"),
            ("cancel", "cancelled"),
            ("canceling", "busy"),
            ("busy", "busy"),
            ("calibrate_doing", "busy"),
            ("downloading", "busy"),
            ("cloud_slicing", "busy"),
            ("sending", "busy"),
            ("unzipping", "busy"),
            ("loading", "busy"),
        ],
    )
    async def test_translates_lifecycle(self, native: str, expected: str) -> None:
        client = responding(reply(status=native, printProgress=1, estimatedTime=60))

        snapshot = await client.query_snapshot()

        assert snapshot.state == expected
        assert snapshot.print.remaining_minutes == (1 if native == "printing" else None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "native",
        [
            pytest.param("not_seen_yet", id="new-firmware"),
            pytest.param("complete", id="internal-state"),
            pytest.param(CODE, id="credential"),
        ],
    )
    async def test_an_unlisted_state_is_unknown(self, native: str) -> None:
        """Firmware adds states. The printer still answers, so it is not offline."""
        client = responding(reply(**{**PRINTING, "status": native}))

        snapshot = await client.query_snapshot()

        assert snapshot.state == "unknown"
        assert snapshot.filename is None
        assert snapshot.bed is not None
        assert snapshot.bed.temperature == 59.5
        assert CODE not in str(snapshot.raw_payload)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["ready", "busy", "canceling", "error"])
    async def test_clears_retired_job(self, state: str) -> None:
        client = responding(reply(**{**PRINTING, "status": state}))

        status = (await client.query_status())["result"]["status"]

        assert status["print_stats"]["filename"] is None
        assert status["print_stats"]["print_duration"] is None
        assert status["print_stats"]["external_current_layer"] is None
        assert status["print_stats"]["external_total_layers"] is None
        assert status["print_stats"]["remaining_minutes"] is None
        assert status["virtual_sdcard"]["progress"] is None
        assert status["extruder"]["temperature"] == 218.5

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["completed", "cancel"])
    async def test_keeps_final_evidence(self, state: str) -> None:
        client = responding(reply(**{**PRINTING, "status": state}))

        snapshot = await client.query_snapshot()

        assert snapshot.filename == "cube.3mf"
        assert snapshot.print.print_duration == 120
        assert snapshot.print.remaining_minutes is None
        assert snapshot.print.external_current_layer is None
        assert snapshot.print.external_total_layers is None

    @pytest.mark.asyncio
    async def test_keeps_zero_readings(self) -> None:
        client = responding(
            reply(
                status="printing",
                printDuration=0,
                printProgress=0,
                estimatedTime=0,
                platTemp=0,
                rightTargetTemp=0,
                coolingFanSpeed=0,
            )
        )

        snapshot = await client.query_snapshot()

        assert snapshot.print == PrintSnapshot(
            state="printing", progress=0, print_duration=0, remaining_minutes=0
        )
        assert snapshot.bed == TemperatureSnapshot(temperature=0)
        assert snapshot.extruder == TemperatureSnapshot(target=0)
        assert snapshot.fan_speed == 0

    @pytest.mark.asyncio
    async def test_keeps_valid_upper_bounds(self) -> None:
        name = "x" * 4092 + ".3mf"
        client = responding(
            reply(
                status="printing",
                printFileName=name,
                printDuration=2**31 - 1,
                printProgress=1,
                printLayer=40,
                targetPrintLayer=40,
                coolingFanSpeed=100,
            )
        )

        snapshot = await client.query_snapshot()

        assert snapshot.print == PrintSnapshot(
            state="printing",
            filename=name,
            print_duration=2**31 - 1,
            progress=1,
            external_current_layer=40,
            external_total_layers=40,
        )
        assert snapshot.fan_speed == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param({}, id="missing"),
            pytest.param(
                dict(
                    printFileName="",
                    printProgress=True,
                    printDuration=False,
                    estimatedTime=[],
                    printLayer="x",
                    targetPrintLayer={},
                    rightTemp="inf",
                    platTemp="NaN",
                    coolingFanSpeed=True,
                ),
                id="malformed",
            ),
            pytest.param(
                dict(
                    printFileName="  ",
                    printProgress=50,
                    printDuration=2**31,
                    estimatedTime=2**31,
                    printLayer=25,
                    targetPrintLayer=10,
                    coolingFanSpeed=101,
                ),
                id="out-of-range",
            ),
            pytest.param(
                dict(
                    printProgress=-1,
                    printDuration=-10,
                    estimatedTime=-100,
                    printLayer=-1,
                    targetPrintLayer=0,
                    coolingFanSpeed=-10,
                ),
                id="negative",
            ),
            pytest.param(
                dict(printLayer=0, targetPrintLayer=1.5, printDuration=2.5),
                id="invalid-counters",
            ),
        ],
    )
    async def test_discards_invalid_readings(self, fields: dict[str, object]) -> None:
        client = responding(reply(status="printing", **fields))

        snapshot = await client.query_snapshot()

        assert snapshot.print == PrintSnapshot(state="printing")
        assert snapshot.bed == TemperatureSnapshot()
        assert snapshot.extruder == TemperatureSnapshot()
        assert snapshot.fan_speed is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name",
        [
            42,
            "../cube",
            "dir\\cube",
            ".",
            "..",
            "cube\x00",
            pytest.param("x" * 4097, id="oversize"),
            CODE + ".3mf",
            SERIAL,
        ],
    )
    async def test_rejects_unsafe_job_identity(self, name: object) -> None:
        client = responding(reply(status="completed", printFileName=name))

        with pytest.raises(ProviderError) as caught:
            await client.query_status()

        assert caught.value.code == "provider_invalid_response"
        assert CODE not in str(caught.value)
        assert SERIAL not in str(caught.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method", "args"),
        [
            ("server_info", ()),
            ("server_config", ()),
            ("printer_config", ()),
            ("list_files", ()),
            ("upload", (Path("missing"), "cube")),
            ("delete_file", ("cube",)),
            ("start", ("cube",)),
            ("pause", ()),
            ("resume", ()),
            ("cancel", ()),
            ("run_gcode", ("M105",)),
            ("emergency_stop", ()),
        ],
        ids=lambda value: value if isinstance(value, str) else None,
    )
    async def test_refuses_unsupported_operations(
        self, method: str, args: tuple[object, ...]
    ) -> None:
        client = FlashForgeClient.from_config(
            CONFIG, transport=httpx.MockTransport(no_io)
        )

        with pytest.raises(ProviderError) as caught:
            await getattr(client, method)(*args)

        assert caught.value.code == "operation_not_supported_for_provider"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "stop", [None, pytest.param(asyncio.Event(), id="timeout")]
    )
    async def test_paces_monitor_updates(
        self, stop: asyncio.Event | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        delays: list[float] = []

        async def record(seconds: float) -> None:
            delays.append(seconds)

        async def expire(waiter: Any, timeout: float) -> None:
            waiter.close()
            delays.append(timeout)
            raise TimeoutError

        monkeypatch.setattr(asyncio, "sleep", record)
        monkeypatch.setattr(asyncio, "wait_for", expire)
        frames: list[dict[str, Any]] = []
        client = responding(reply(status="pause", printFileName="cube.3mf"))

        async def receive(frame: dict[str, Any]) -> None:
            frames.append(frame)
            if stop is not None and len(frames) == 2:
                stop.set()

        await client.subscribe_status(receive, stop_event=stop)

        assert delays == [2.0]
        assert len(frames) == (1 if stop is None else 2)
        for frame in frames:
            assert frame["print_stats"]["state"] == "paused"
            assert frame["print_stats"]["filename"] == "cube.3mf"

    @pytest.mark.asyncio
    async def test_delivers_one_snapshot(self) -> None:
        snapshots: list[PrinterSnapshot] = []
        stop = asyncio.Event()
        client = responding(reply(**PRINTING))

        async def receive(snapshot: PrinterSnapshot) -> None:
            snapshots.append(snapshot)
            stop.set()

        async with asyncio.timeout(1):
            await client.subscribe_snapshots(receive, stop_event=stop)

        (snapshot,) = snapshots
        assert snapshot.progress == 0.25
        assert snapshot.print.remaining_minutes == 2

    @pytest.mark.asyncio
    async def test_propagates_callback_failure(self) -> None:
        client = responding(reply(status="ready"))

        async def reject(snapshot: PrinterSnapshot) -> None:
            raise RuntimeError("consumer stopped")

        with pytest.raises(RuntimeError, match="consumer stopped"):
            await client.subscribe_snapshots(reject)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pid", "override", "factor"),
        [
            (35, 50, 0.5),
            ("0024", 150, 1.5),
            (38, 500, 5),
            ("0026", 300, 3),
            (35, 151, None),
            (38, 501, None),
            (35, 0, None),
            (35, True, None),
            (35, None, None),
            (35, "inf", None),
            (35, 120.5, None),
            (35, -200, None),
        ],
    )
    async def test_reads_reported_override(self, pid, override, factor) -> None:
        printer = responding(
            reply(**PRINTING, pid=pid, printSpeedAdjust=override, currentPrintSpeed=42)
        )

        snapshot = await printer.query_snapshot()

        assert snapshot.gcode_move.speed_factor == factor
        assert snapshot.fan_speed == 0.5

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "detail",
        [{"estimatedRightWeight": x} for x in (None, True, 0, -1, "inf", 10**12)]
        + [
            {"estimatedLeftWeight": 1},
            {"estimatedLeftWeight": -1},
            {"printFileName": ""},
            {"status": "ready"},
            {"status": "cancel"},
            {"nozzleTemps": [200, 202]},
            {"nozzleTargetTemps": [200, 202]},
            {"nozzleCnt": 4, "status": "completed"},
            {"nozzleCnt": "4"},
            {"nozzleCnt": True},
            {"pid": 40},
        ],
    )
    async def test_rejects_ambiguous_weight(self, detail) -> None:
        printer = responding(
            reply(**{**PRINTING, "estimatedRightWeight": 25, **detail})
        )

        snapshot = await printer.query_snapshot()

        assert snapshot.print.slicer_filament_g is snapshot.print.filament_used is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("temperatures", "expected"),
        [
            (None, None),
            ("test", None),
            ([200, 201], None),
            ([0, 0, True, 0], None),
            ([None, 42, 206, None], 206),
        ],
    )
    async def test_omits_malformed_creator_readings(
        self, temperatures, expected
    ) -> None:
        client = responding(
            reply(
                **PRINTING,
                pid=41,
                matlStationInfo={"currentSlot": 3},
                nozzleTemps=temperatures,
                nozzleTargetTemps=[0, 0, 210, 0],
            )
        )

        snapshot = await client.query_snapshot()

        assert snapshot.extruder is not None
        assert snapshot.extruder.temperature == expected
        assert snapshot.extruder.target == 210

    @pytest.mark.asyncio
    async def test_selects_the_right_hotend(self) -> None:
        printer = responding(
            reply(
                status="printing",
                pid=40,
                nozzleTemps=[219.6, 25.1, 24.9, 25],
                nozzleTargetTemps=[220, 0, 0, 0],
                chamberTemp=-91,
                currentPrintSpeed=118,
            )
        )

        snapshot = await printer.query_snapshot()

        assert snapshot.extruder is not None
        assert snapshot.extruder.temperature is snapshot.extruder.target is None
        assert snapshot.chamber is None
        assert snapshot.gcode_move.speed_factor is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pid", [40, 41, "0028", "0029", "28", "29"])
    @pytest.mark.parametrize("slot", [1, 2, 3, 4])
    async def test_uses_the_selected_creator_tool(self, pid, slot) -> None:
        client = responding(
            reply(
                **PRINTING,
                pid=pid,
                nozzleCnt=4,
                nozzleTemps=[119, 120, 209, 193],
                nozzleTargetTemps=[120, 120, 210, 140],
                matlStationInfo={"currentSlot": slot},
            )
        )

        snapshot = await client.query_snapshot()

        assert snapshot.active_extruder == (
            "extruder" if slot == 1 else f"extruder{slot - 1}"
        )
        assert snapshot.extruder is not None
        assert snapshot.extruder.temperature == [119, 120, 209, 193][slot - 1]
        assert snapshot.extruder.target == [120, 120, 210, 140][slot - 1]
        assert [
            snapshot.temperatures[f"temperature_sensor nozzle T{i}"].temperature
            for i in range(4)
        ] == [119, 120, 209, 193]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "station",
        [None, [], {}]
        + [{"currentSlot": slot} for slot in [0, -1, 5, True, 1.5, "T1"]],
    )
    async def test_avoids_guessing_the_creator_tool(self, station) -> None:
        client = responding(
            reply(
                **PRINTING,
                pid=40,
                nozzleTemps=[119, 119, 119, 220],
                nozzleTargetTemps=[120, 120, 120, 220],
                matlStationInfo=station,
            )
        )

        snapshot = await client.query_snapshot()

        assert snapshot.active_extruder is None
        assert snapshot.extruder is not None
        assert snapshot.extruder.temperature is snapshot.extruder.target is None
        assert snapshot.temperatures["temperature_sensor nozzle T3"].temperature == 220

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pid", "reading", "expected"),
        [
            (41, 22, 22),
            ("0029", 28.5, 28.5),
            (40, -80, None),
            (41, -108, None),
            (41, True, None),
            (41, "nan", None),
            (38, 0, None),
        ],
    )
    async def test_recognizes_valid_chamber_readings(
        self, pid, reading, expected
    ) -> None:
        client = responding(
            reply(**PRINTING, pid=pid, chamberTemp=reading, chamberTargetTemp=0)
        )

        snapshot = await client.query_snapshot()

        assert (snapshot.chamber.temperature if snapshot.chamber else None) == expected
        if expected is not None:
            assert snapshot.chamber is not None and snapshot.chamber.target == 0


@pytest.mark.asyncio
class TestFlashForgeModelCode:
    @pytest.mark.parametrize(
        ("pid", "code"),
        [
            pytest.param(35, "0023", id="number"),
            pytest.param("0024", "0024", id="padded-text"),
            pytest.param("29", "0029", id="short-text"),
            pytest.param(None, None, id="absent"),
            pytest.param(True, None, id="boolean"),
            pytest.param("", None, id="blank"),
            pytest.param("x" * 65, None, id="oversized"),
        ],
    )
    async def test_reads_the_product_code(self, pid: object, code: str | None) -> None:
        assert await responding(reply(status="ready", pid=pid)).model_code() == code

    async def test_reports_a_refused_login(self) -> None:
        with pytest.raises(ProviderError) as caught:
            await responding(httpx.Response(200, json={"code": 1})).model_code()

        assert caught.value.code == "provider_authentication_failed"
