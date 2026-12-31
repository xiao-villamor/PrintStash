"""The Duet monitor must read DSF over real HTTP without leaving sessions behind."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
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

    async def test_dispatches_in_owned_sessions(self, tmp_path, printer) -> None:
        url, device = printer
        device.password = "test-password"
        device.set_state("idle")
        path = tmp_path / "part.gcode"
        path.write_bytes(b"G28")
        queue = NativeQueue(DuetConfig(url, device.password), "enabled")

        await queue.upload(path, path.name)
        assert not device.sessions
        await queue.start(path.name)

        assert device.files == {"0:/gcodes/part.gcode": b"G28"}
        assert device.codes == ['M32 "0:/gcodes/part.gcode"']
        assert not device.sessions
        snapshot = await DuetClient(url, password=device.password).query_snapshot()
        assert (snapshot.state, snapshot.filename) == ("printing", path.name)

    @pytest.mark.parametrize("state", ["idle", "processing"], ids=["missing", "busy"])
    async def test_a_refused_start_is_sent_once(self, printer, state) -> None:
        url, device = printer
        device.set_state(state)

        with pytest.raises(ProviderError) as error:
            await NativeQueue(DuetConfig(url), "enabled").start("part.gcode")

        assert error.value.code == "dispatch_outcome_unknown"
        assert device.codes == ['M32 "0:/gcodes/part.gcode"']
        assert not device.sessions

    @pytest.mark.parametrize(
        ("action", "state", "codes", "reached"),
        [
            pytest.param("pause", "processing", ["M25"], "paused", id="pause"),
            pytest.param("resume", "paused", ["M24"], "printing", id="resume"),
            pytest.param("cancel", "paused", ["M0"], "cancelled", id="cancel-paused"),
            pytest.param(
                "cancel", "processing", ["M25", "M0"], "cancelled", id="cancel-running"
            ),
        ],
    )
    async def test_confirms_a_control(
        self, printer, action, state, codes, reached
    ) -> None:
        url, device = printer
        device.set_state(state)

        await getattr(NativeQueue(DuetConfig(url), "enabled"), action)()

        assert device.codes == codes
        assert (await DuetClient(url).query_snapshot()).state == reached
        assert not device.sessions

    @pytest.mark.parametrize(
        ("action", "state"),
        [
            pytest.param("resume", "idle", id="resume-idle"),
            pytest.param("resume", "processing", id="resume-running"),
            pytest.param("pause", "completed", id="pause-finished"),
            pytest.param("cancel", "idle", id="cancel-idle"),
            pytest.param("cancel", "halted", id="cancel-halted"),
        ],
    )
    async def test_sends_no_control_without_its_print(
        self, printer, action, state
    ) -> None:
        url, device = printer
        device.set_state(state)

        with pytest.raises(ProviderError) as error:
            await getattr(NativeQueue(DuetConfig(url), "enabled"), action)()

        assert error.value.code == "provider_command_rejected"
        assert device.codes == []
        assert not device.sessions
