"""The Duet monitor must read DSF over real HTTP without leaving sessions behind."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
from fastapi import Request, Response
from printstash_core.printers import DuetConfig
from printstash_core.printers.duet import DuetClient
from printstash_core.printers.models import ProviderError
from printstash_core.printers.native_queue import NativeQueue
from printstash_core_testkit import start_server
from printstash_core_testkit.mock_duet import DuetDevice, create_app, printing_device

from app.db.models import PrinterProvider
from app.modules.printing.printer_provider import DuetProvider, build_provider_registry
from tests.factories import printer_config


@pytest.fixture
def printer() -> Iterator[tuple[str, DuetDevice]]:
    app, device = create_app()
    server = start_server(app)
    try:
        yield server.base_url, device
    finally:
        server.stop()


@pytest.mark.asyncio
class TestDuet:
    async def test_replays_idle_trace(self, printer: tuple[str, DuetDevice]) -> None:
        url, device = printer
        device.set_state("idle")

        snapshot = await DuetClient(url).query_snapshot()

        assert snapshot.state == "standby"
        assert snapshot.filename is snapshot.progress is None
        assert snapshot.extruder is not None
        assert snapshot.bed is not None
        assert snapshot.extruder.temperature == 56.4
        assert snapshot.extruder.target == 0
        assert snapshot.bed.temperature == 29.6
        assert snapshot.fan_speed == 0
        assert snapshot.gcode_move.speed_factor == 1
        assert device.requests == 1
        assert not device.sessions

    async def test_serves_printing_device(self) -> None:
        server = start_server(printing_device())
        try:
            config = printer_config(
                provider=PrinterProvider.DUET, duet_url=server.base_url
            )
            client = build_provider_registry()(config)
            assert isinstance(client, DuetProvider)
            snapshot = await client.query_snapshot()
        finally:
            server.stop()

        assert snapshot.state == "printing"
        assert snapshot.filename == "cube.gcode"
        assert snapshot.progress == 0.25
        assert snapshot.print.print_duration == 120
        assert snapshot.print.remaining_minutes == 2
        assert snapshot.print.external_current_layer == 10
        assert snapshot.print.external_total_layers == 40
        assert snapshot.extruder is not None
        assert snapshot.bed is not None
        assert snapshot.extruder.temperature == 218.5
        assert snapshot.bed.temperature == 59.5
        assert snapshot.fan_speed == 0.5
        assert snapshot.gcode_move.speed_factor == 1.25

    async def test_tracks_changes(self, printer: tuple[str, DuetDevice]) -> None:
        url, device = printer
        device.password = "test & +?"
        config = printer_config(
            provider=PrinterProvider.DUET, duet_url=url, duet_password=device.password
        )
        client = build_provider_registry()(config)
        assert isinstance(client, DuetProvider)

        first = await client.query_snapshot()
        async with httpx.AsyncClient(base_url=url, trust_env=False) as control:
            (
                await control.post("/emulator/state", params={"status": "paused"})
            ).raise_for_status()
            paused = await client.query_snapshot()
            (
                await control.post("/emulator/state", params={"status": "completed"})
            ).raise_for_status()
            done = await client.query_snapshot()
            health = (await control.get("/health")).json()

        assert (first.state, paused.state, done.state) == (
            "printing",
            "paused",
            "complete",
        )
        assert first.filename == paused.filename == done.filename == "cube.gcode"
        assert done.print.print_duration == 210
        assert health == {"requests": 3, "sessions": 0}
        assert not device.sessions

    @pytest.mark.parametrize(
        "password", [None, "wrong-password"], ids=["missing", "wrong"]
    )
    async def test_denies_unauthorized(
        self, printer: tuple[str, DuetDevice], password: str | None
    ) -> None:
        url, device = printer
        device.password = "test-password"

        with pytest.raises(ProviderError) as caught:
            await DuetClient(url, password=password).query_status()

        assert caught.value.code == "provider_authentication_failed"
        assert not device.sessions
        assert device.requests == 0

    async def test_refuses_invalid_sessions(
        self, printer: tuple[str, DuetDevice]
    ) -> None:
        url, device = printer
        async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
            response = await client.get("/machine/connect")
            headers = {"X-Session-Key": response.json()["sessionKey"]}
            closed = await client.get("/machine/disconnect", headers=headers)
            replay = await client.get("/machine/status", headers=headers)
            missing = await client.get("/machine/status")

        assert closed.status_code == 204
        assert replay.status_code == missing.status_code == 403
        assert not device.sessions

    @pytest.mark.parametrize("reply", ["", "Error: bad file"])
    async def test_dispatches_in_owned_sessions(self, tmp_path, reply):
        emulator, device = create_app()
        device.password = "test-password"
        device.set_state("idle")
        writes = []

        @emulator.put("/machine/file/0:/gcodes/cube.gcode")
        async def upload(request: Request):
            device.session(request)
            writes.append(await request.body())
            return Response(status_code=201)

        @emulator.post("/machine/code")
        async def code(request: Request):
            device.session(request)
            writes.append(await request.body())
            if not reply:
                device.set_state("processing")
            return Response(reply)

        server = start_server(emulator)
        try:
            path = tmp_path / "cube.gcode"
            path.write_bytes(b"G28")
            queue = NativeQueue(DuetConfig(server.base_url, device.password), "enabled")
            await queue.upload(path, path.name)
            assert writes == [b"G28"]
            assert not device.sessions
            if reply:
                with pytest.raises(ProviderError) as error:
                    await queue.start(path.name)
                assert error.value.code == "dispatch_outcome_unknown"
            else:
                await queue.start(path.name)
                assert (
                    await DuetClient(
                        server.base_url, password=device.password
                    ).query_snapshot()
                ).filename == path.name
            assert writes == [b"G28", b'M32 "0:/gcodes/cube.gcode"']
            assert not device.sessions
        finally:
            server.stop()
