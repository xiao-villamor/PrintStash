"""A LAN monitor authenticates every status request against the paired printer."""

from collections.abc import Iterator
from contextlib import nullcontext

import httpx
import pytest
from printstash_core.printers import FlashForgeConfig, ProviderError, native_queue
from printstash_core.printers.flashforge import FlashForgeClient
from printstash_core.printers.native_queue import NativeQueue
from printstash_core_testkit.mock_flashforge import (
    FlashForgeDevice,
    StartAnswer,
    create_app,
)

from app.db.models import Printer, PrinterProvider
from app.modules.printing.printer_provider import (
    FlashForgeProvider,
    build_provider_registry,
)
from tests.factories import printer_config
from tests.fakes.server import start_server


@pytest.fixture
def printer(
    request: pytest.FixtureRequest,
) -> Iterator[tuple[FlashForgeDevice, Printer]]:
    app, device = create_app(getattr(request, "param", "5m"))
    server = start_server(app)
    try:
        yield (
            device,
            printer_config(
                provider=PrinterProvider.FLASHFORGE,
                flashforge_url=server.base_url,
                flashforge_serial=device.serial,
                flashforge_check_code=device.check_code,
            ),
        )
    finally:
        server.stop()


def _flashforge_provider(config: Printer) -> FlashForgeProvider:
    provider = build_provider_registry()(config)
    assert isinstance(provider, FlashForgeProvider)
    return provider


def _queue(device: FlashForgeDevice, row: Printer) -> NativeQueue:
    assert row.flashforge_url is not None
    return NativeQueue(
        FlashForgeConfig(row.flashforge_url, device.serial, device.check_code),
        "enabled",
    )


class TestFlashForge:
    @pytest.mark.asyncio
    async def test_reads_native_status_over_http(self, printer):
        device, config = printer
        provider = _flashforge_provider(config)

        snapshot = await provider.query_snapshot()

        assert device.requests == 1
        assert snapshot.state == "printing"
        assert snapshot.filename == "cube.3mf"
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
        assert snapshot.chamber is None

    @pytest.mark.asyncio
    async def test_refuses_an_unpaired_client(self, printer):
        device, config = printer
        config.flashforge_check_code = "wrong-code"
        provider = _flashforge_provider(config)

        with pytest.raises(ProviderError) as failure:
            await provider.query_snapshot()

        assert device.requests == 1
        assert failure.value.code == "provider_authentication_failed"
        assert device.serial not in failure.value.detail
        assert "wrong-code" not in failure.value.detail

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("trace", "state", "minutes", "layer", "temperature", "estimate"),
        [
            ("5m", "printing", 2, 10, 218.5, None),
            ("5m-pro", "printing", None, None, 205, 12.5),
            ("ad5x", "printing", 422, 95, 218.6199951171875, 153.27000427246094),
            ("5m-start", "printing", None, None, None, None),
            ("5m-pro-ready", "standby", None, None, None, None),
            ("creator5", "complete", None, None, None, None),
            ("creator5-printing", "printing", 55, None, 220, None),
            ("creator5-pro-example", "printing", 31, 42, None, None),
        ],
    )
    async def test_reads_the_selected_trace(
        self, trace, state, minutes, layer, temperature, estimate
    ):
        app, device = create_app(trace)
        server = start_server(app)
        try:
            config = printer_config(
                provider=PrinterProvider.FLASHFORGE,
                flashforge_url=server.base_url,
                flashforge_serial=device.serial,
                flashforge_check_code=device.check_code,
            )
            snapshot = await _flashforge_provider(config).query_snapshot()
        finally:
            server.stop()

        assert snapshot.state == state
        assert snapshot.print.remaining_minutes == minutes
        assert snapshot.print.external_current_layer == layer
        assert snapshot.extruder is not None
        assert snapshot.extruder.temperature == temperature
        assert snapshot.print.slicer_filament_g == estimate
        assert snapshot.print.filament_used is None
        if trace == "creator5-pro-example":
            assert snapshot.chamber is not None
            assert snapshot.chamber.temperature == 38.2
        else:
            assert snapshot.chamber is None
        assert device.requests == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("printer", ["creator5-pro"], indirect=True)
    async def test_replays_tool_changes(self, printer):
        device, config = printer
        provider = _flashforge_provider(config)
        expected = [
            ("printing", 1, 215, 215, 22, 16),
            ("printing", 12, 209, 210, 26, 14),
            ("printing", 27, 204, 205, 26, 13),
            ("printing", 62, 215, 215, 28, 10),
            ("cancelled", None, None, None, 27, None),
        ]
        async with httpx.AsyncClient(base_url=config.flashforge_url) as control:
            for index, row in enumerate(expected):
                snapshot = await provider.query_snapshot()
                assert snapshot.chamber is not None
                assert snapshot.extruder is not None
                assert (
                    snapshot.state,
                    snapshot.print.external_current_layer,
                    snapshot.extruder.temperature,
                    snapshot.extruder.target,
                    snapshot.chamber.temperature,
                    snapshot.print.remaining_minutes,
                ) == row
                assert (
                    snapshot.print.slicer_filament_g
                    is snapshot.print.filament_used
                    is None
                )
                response = await control.post("/emulator/advance")
                assert response.json() == {"advanced": index < len(expected) - 1}
        assert device.requests == len(expected)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("printer", ["ad5x-finish"], indirect=True)
    async def test_replays_an_ad5x_completion(self, printer):
        device, config = printer
        provider = _flashforge_provider(config)

        printing = await provider.query_snapshot()
        assert device.advance()
        finished = await provider.query_snapshot()

        assert printing.extruder is not None
        assert printing.extruder.temperature == pytest.approx(220.22)
        assert printing.print.remaining_minutes == 14
        assert finished.print.remaining_minutes is None
        assert finished.state == "complete"
        assert finished.print.print_duration == 1296
        assert finished.print.slicer_filament_g == printing.print.slicer_filament_g
        assert finished.print.slicer_filament_g == pytest.approx(6.38)
        assert printing.print.filament_used is finished.print.filament_used is None
        assert not device.advance()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("answer", "code"),
        [
            (StartAnswer.PRINTS, None),
            (StartAnswer.IGNORES, "dispatch_outcome_unknown"),
            (StartAnswer.REFUSES, "provider_command_rejected"),
        ],
    )
    async def test_believes_a_start_only_when_the_file_prints(
        self, printer, tmp_path, monkeypatch, answer, code
    ):
        monkeypatch.setattr(native_queue, "_FLASHFORGE_START_S", 1)
        device, row = printer
        device.start_answer = answer
        device.detail = {"status": "completed", "printFileName": "cube.gcode"}
        path = tmp_path / "cube.gcode"
        path.write_bytes(b"G28")
        queue = _queue(device, row)
        await queue.upload(path, path.name)

        with (
            nullcontext() if code is None else pytest.raises(ProviderError, match=code)
        ):
            await queue.start(path.name)

        assert device.starts == [path.name]

    @pytest.mark.asyncio
    async def test_a_busy_printer_refuses_a_start(self, printer):
        device, row = printer
        device.start_answer = StartAnswer.PRINTS
        device.files["cube.gcode"] = b"G28"

        with pytest.raises(ProviderError, match="provider_command_rejected"):
            await _queue(device, row).start("cube.gcode")

        assert device.detail["printFileName"] == "cube.3mf"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ends", ["cancel", "ready"])
    async def test_follows_a_print_until_it_is_cancelled(self, printer, ends):
        device, row = printer
        device.cancelled_state = ends
        queue = _queue(device, row)

        await queue.pause()
        assert device.detail["status"] == "pause"
        await queue.resume()
        assert device.detail["status"] == "printing"
        await queue.cancel()

        assert device.detail["status"] == ends

    @pytest.mark.asyncio
    async def test_keeps_upload_separate(self, printer, tmp_path):
        device, row = printer
        device.start_answer = StartAnswer.PRINTS
        device.detail = {"status": "ready"}
        path = tmp_path / "cube.gcode"
        path.write_bytes(b"G28")
        config = FlashForgeConfig(row.flashforge_url, device.serial, device.check_code)
        reader = FlashForgeClient.from_config(config)
        queue = NativeQueue(config, "enabled")

        await queue.upload(path, path.name)

        assert device.files == {path.name: b"G28"}
        assert device.starts == []
        assert (await reader.query_snapshot()).state == "standby"

        await queue.start(path.name)

        snapshot = await reader.query_snapshot()
        assert (snapshot.state, snapshot.filename) == ("printing", path.name)
