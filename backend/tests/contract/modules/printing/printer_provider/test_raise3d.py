"""RaiseTouch must authenticate loopback polls before disclosing printer telemetry."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
from printstash_core.printers.models import (
    ProviderError,
    Raise3DConfig,
    TemperatureSnapshot,
)
from printstash_core.printers.native_queue import NativeQueue
from printstash_core.printers.raise3d import Raise3DClient
from printstash_core_testkit import start_server
from printstash_core_testkit.mock_raise3d import (
    Raise3DDevice,
    create_app,
    printing_device,
)

from app.db.models import PrinterProvider
from app.modules.printing.printer_provider import build_provider_registry
from tests.factories import printer_config


@pytest.fixture
def printer() -> Iterator[tuple[str, Raise3DDevice]]:
    app, device = create_app()
    server = start_server(app)
    try:
        yield server.base_url, device
    finally:
        server.stop()


@pytest.fixture
def writable() -> Iterator[tuple[NativeQueue, Raise3DDevice, Raise3DClient]]:
    app, device = create_app(allow_writes=True)
    device.uploaded, device.name = b"G28", "part.gcode"
    server = start_server(app)
    try:
        config = Raise3DConfig(server.base_url, device.password)
        yield NativeQueue(config, "enabled"), device, Raise3DClient.from_config(config)
    finally:
        server.stop()


@pytest.mark.asyncio
class TestRaise3DQueue:
    @pytest.mark.parametrize("state", ["idle", "stopped"])
    async def test_starts_on_a_free_printer(self, writable, state) -> None:
        queue, device, client = writable
        device.status = state

        await queue.start("part.gcode")

        assert device.starts == 1
        assert (await client.query_snapshot()).filename == "part.gcode"

    @pytest.mark.parametrize(
        ("state", "reason"),
        [
            pytest.param("completed", "printer_not_ready", id="finished-view"),
            pytest.param("error", "printer_not_ready", id="error"),
            pytest.param("busy", "printer_busy", id="busy"),
            pytest.param("running", "printer_busy", id="running"),
            pytest.param("paused", "printer_busy", id="paused"),
        ],
    )
    async def test_says_why_no_start_was_sent(self, writable, state, reason) -> None:
        queue, device, _ = writable
        device.status = state

        with pytest.raises(ProviderError) as error:
            await queue.start("part.gcode")

        assert error.value.code == reason
        assert device.starts == 0

    @pytest.mark.parametrize(
        ("state", "shown"),
        [
            pytest.param("completed", None, id="finished-view"),
            pytest.param("stopped", "cancelled", id="closed-view"),
            pytest.param("idle", "standby", id="idle"),
            pytest.param("paused", "paused", id="paused"),
        ],
    )
    async def test_the_last_run_says_whether_a_new_one_can_follow(
        self, writable, state, shown
    ) -> None:
        _, device, client = writable
        device.status = state

        assert (await client.last_run()).state == shown

    async def test_a_refused_start_is_uncertain(self, writable) -> None:
        queue, device, _ = writable
        device.status = "idle"

        with pytest.raises(ProviderError) as error:
            await queue.start("other.gcode")

        assert error.value.code == "dispatch_outcome_unknown"
        assert device.starts == 0

    async def test_shows_a_control_being_carried_out(self, writable) -> None:
        queue, _, client = writable

        await queue.pause()

        assert (await client.query_snapshot()).state == "busy"
        assert (await client.query_snapshot()).state == "paused"


@pytest.mark.asyncio
class TestRaise3D:
    async def test_replays_public_trace(self) -> None:
        server = start_server(printing_device())
        try:
            printer = printer_config(
                provider=PrinterProvider.RAISE3D,
                raise3d_url=server.base_url,
                raise3d_password="test-password",
            )
            client = build_provider_registry().build_for_printer(printer)
            snapshot = await client.query_snapshot()
        finally:
            server.stop()

        assert snapshot.state == "printing"
        assert snapshot.filename == "demo.gcode"
        assert snapshot.progress == pytest.approx(0.011019070148468018)
        assert snapshot.print.total_duration == 444
        assert snapshot.print.print_duration is None
        assert snapshot.print.remaining_minutes == 55
        assert snapshot.print.external_current_layer == 6
        assert snapshot.print.external_total_layers == 43
        assert snapshot.print.run_id
        assert "TESTSERIAL" not in repr(snapshot)
        assert snapshot.print.filament_used is snapshot.print.slicer_filament_g is None
        assert snapshot.extruder == TemperatureSnapshot(276, 275)
        assert snapshot.temperatures[
            "temperature_sensor nozzle T1"
        ] == TemperatureSnapshot(276, 275)
        assert snapshot.bed == TemperatureSnapshot(99, 100)
        assert snapshot.fan_speed == 0.5
        assert snapshot.gcode_move.speed_factor == 1

    async def test_accepts_documented_login(
        self, printer: tuple[str, Raise3DDevice]
    ) -> None:
        url, device = printer
        device.password = "123456"

        async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
            response = await client.get(
                "/v1/login",
                params={
                    "timestamp": "1503477369615",
                    "sign": "ed416d3d02cf58efe4f65d3bbc8a4dc6",
                },
            )
            token = response.json()["data"]["token"]
            job = await client.get("/v1/job/currentjob", params={"token": token})

        assert job.json()["data"] == {
            "job_status": "running",
            "file_name": "Local/demo.gcode",
            "job_id": "TESTSERIAL01_TESTSERIAL02_demo",
            "printed_time": 444,
            "total_time": 3689,
            "printed_layer": 6,
            "total_layer": 43,
            "print_progress": 1.1019070148468018,
        }

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            ("paused", "paused"),
            ("running", "printing"),
            ("completed", "complete"),
            ("stopped", "cancelled"),
            ("idle", "standby"),
            ("busy", "busy"),
            ("error", "attention"),
        ],
    )
    async def test_switches_scenarios(
        self, printer: tuple[str, Raise3DDevice], status: str, expected: str
    ) -> None:
        url, device = printer
        device.password = "  fake +&?雪  "
        client = Raise3DClient(url, password=device.password)
        first = await client.query_snapshot()

        async with httpx.AsyncClient(base_url=url, trust_env=False) as control:
            change = await control.post("/emulator/state", params={"status": status})
            second = await client.query_snapshot()
            health = await control.get("/health")

        assert first.state == "printing"
        assert change.json() == {"status": status}
        assert second.state == expected
        assert health.json() == {"requests": 10, "logins": 1, "starts": 0}

    async def test_refreshes_expired_token(
        self, printer: tuple[str, Raise3DDevice]
    ) -> None:
        url, device = printer
        client = Raise3DClient(url, password=device.password)
        first = await client.query_snapshot()
        device.tokens.clear()

        second = await client.query_snapshot()

        assert first == second
        assert device.logins == 2

    @pytest.mark.parametrize(
        "path",
        [
            "printer/runningstatus",
            "job/currentjob",
            "printer/basic",
            "printer/nozzle1",
            "printer/nozzle2",
        ],
    )
    async def test_refuses_missing_token(
        self, printer: tuple[str, Raise3DDevice], path: str
    ) -> None:
        url, _ = printer

        async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
            response = await client.get(f"/v1/{path}")

        assert response.status_code == 200
        assert response.json() == {
            "status": 0,
            "error": {"code": 401, "msg": "token error"},
        }

    async def test_rejects_password(self, printer: tuple[str, Raise3DDevice]) -> None:
        url, device = printer

        with pytest.raises(ProviderError) as caught:
            await Raise3DClient(url, password="wrong-password").query_status()

        assert caught.value.code == "provider_authentication_failed"
        assert not device.tokens
        assert device.requests == 0

    async def test_refuses_commands(self, printer: tuple[str, Raise3DDevice]) -> None:
        url, device = printer
        await Raise3DClient(url, password=device.password).query_snapshot()
        token = next(iter(device.tokens))

        async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
            response = await client.post(
                "/v1/job/currentjob", params={"token": token, "operate": "stop"}
            )

        assert response.status_code == 405
        assert device.status == "running"
