"""Every provider reaches a printer whose address ends in ``.local``.

The multicast answer is stood in for; the connections that follow are real, to each
provider's emulator. The name resolves nowhere else, so a client that opened a connection
its own way would fail here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import pycentauri.client as pycentauri_client
import pytest
from fastapi import FastAPI
from printstash_core.printers import CrealityLanConfig
from printstash_core.printers.native_queue import NativeQueue
from printstash_core_testkit import (
    mock_creality,
    mock_duet,
    mock_flashforge,
    mock_octoprint,
    mock_printer,
    mock_prusalink,
    mock_raise3d,
    mock_ultimaker,
)

from app.db.models import PrinterProvider
from app.modules.printing.bambu_adapter import BambuLanProvider
from app.modules.printing.camera_media.network import (
    CameraUnavailable,
    camera_target,
)
from app.modules.printing.discovery import network
from app.modules.printing.elegoo_centauri import ElegooCentauriClient
from app.modules.printing.printer_provider import (
    build_provider_registry,
    status_from_reply,
)
from tests.factories import printer_config
from tests.fakes.discovery_network import FakeNetwork
from tests.fakes.mock_bambu import FakeFtpTls, make_mqtt_factory
from tests.fakes.mock_centauri import start_cc1_server
from tests.fakes.print_sim import PrintSim
from tests.fakes.server import start_server

NAME = "workshop.local"
REGISTRY = build_provider_registry()

OVER_HTTP: dict[PrinterProvider, tuple[Callable[[], FastAPI], str, dict[str, Any]]] = {
    PrinterProvider.MOONRAKER: (
        lambda: mock_printer.create_app()[0],
        "moonraker_url",
        {},
    ),
    PrinterProvider.OCTOPRINT: (
        lambda: mock_octoprint.create_app()[0],
        "octoprint_url",
        {},
    ),
    PrinterProvider.PRUSALINK: (
        lambda: mock_prusalink.create_app(api_key="key")[0],
        "prusalink_url",
        {"prusalink_auth_mode": "api_key", "prusalink_api_key": "key"},
    ),
    PrinterProvider.FLASHFORGE: (
        mock_flashforge.printing_device,
        "flashforge_url",
        {"flashforge_check_code": "test-code"},
    ),
    PrinterProvider.CREALITY_LAN: (mock_creality.printing_device, "creality_url", {}),
    PrinterProvider.DUET: (mock_duet.printing_device, "duet_url", {}),
    PrinterProvider.ULTIMAKER: (mock_ultimaker.printing_device, "ultimaker_url", {}),
    PrinterProvider.RAISE3D: (
        mock_raise3d.printing_device,
        "raise3d_url",
        {"raise3d_password": "test-password"},
    ),
}
WITH_FIXED_PORTS = {PrinterProvider.BAMBU_LAN, PrinterProvider.ELEGOO_CENTAURI}


@pytest.fixture
def lan() -> Iterator[FakeNetwork]:
    lan = FakeNetwork(names={NAME: "127.0.0.1"})
    network.bind(lan)
    yield lan
    network.bind(None)


def has_status(reply: dict[str, Any]) -> bool:
    status = status_from_reply(reply)
    return status is not None and "print_stats" in status


class TestLocalNames:
    def test_covers_every_provider(self):
        assert OVER_HTTP.keys() | WITH_FIXED_PORTS == set(PrinterProvider)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("provider", list(OVER_HTTP))
    async def test_reads_a_printer_by_name(self, lan, provider):
        emulator, field, credentials = OVER_HTTP[provider]
        server = start_server(emulator())
        scheme = "ws" if provider is PrinterProvider.CREALITY_LAN else "http"
        address: dict[str, Any] = {field: f"{scheme}://{NAME}:{server.port}"}
        try:
            client = REGISTRY(
                printer_config(provider=provider, **address, **credentials)
            )
            reply = await client.query_status()
        finally:
            server.stop()

        assert has_status(reply)
        assert lan.asked == [NAME]

    @pytest.mark.asyncio
    async def test_controls_a_creality_by_name(self, lan):
        app, device = mock_creality.create_app()
        server = start_server(app)
        queue = NativeQueue(CrealityLanConfig(f"ws://{NAME}:{server.port}"), "enabled")
        try:
            with pytest.raises(Exception, match="native_request_failed|rejected"):
                async with asyncio.timeout(3):
                    await queue.resume()
        finally:
            server.stop()

        assert device.connections > 0

    @pytest.mark.asyncio
    async def test_reads_a_centauri_carbon_by_name(self, lan, monkeypatch):
        running = start_cc1_server(
            PrintSim(total_mm=1, total_seconds=10, print_seconds=5)
        )
        monkeypatch.setattr(pycentauri_client, "WS_PORT", running.port)
        client = ElegooCentauriClient(NAME, model="elegoo_centauri_carbon")
        try:
            reply = await client.query_status()
        finally:
            running.stop()

        assert has_status(reply)

    @pytest.mark.asyncio
    async def test_dials_a_bambu_by_name(self, lan, monkeypatch, tmp_path):
        dialled: list[str] = []
        sim = PrintSim(total_mm=1, total_seconds=600, print_seconds=600)
        sim.start("cube.gcode")
        build, _ = make_mqtt_factory(sim)

        def mqtt():
            client = build()
            connect = client.connect

            def record(host: str, *args: Any, **kwargs: Any) -> None:
                dialled.append(host)
                connect(host, *args, **kwargs)

            client.connect = record
            return client

        ftps = FakeFtpTls()
        provider = BambuLanProvider(NAME, "S", "code", mqtt_client_factory=mqtt)
        monkeypatch.setattr(provider, "_ftps_client", lambda: ftps)
        gcode = tmp_path / "part.gcode"
        gcode.write_bytes(b"G28")

        await provider.query_status()
        await provider.pause()
        await provider.upload(gcode, "part.gcode")

        assert set(dialled) == {"127.0.0.1"}
        assert ftps.connected_host == "127.0.0.1"

    @pytest.mark.asyncio
    async def test_pins_a_camera_by_name(self, lan):
        lan.names[NAME] = "192.168.50.7"

        target = await camera_target(f"https://{NAME}:6000", "192.168.50.0/24")

        assert (target.host, target.ip) == (NAME, "192.168.50.7")

    @pytest.mark.asyncio
    async def test_refuses_a_camera_name_outside_the_allowed_networks(self, lan):
        lan.names[NAME] = "192.168.99.7"

        with pytest.raises(CameraUnavailable):
            await camera_target(f"https://{NAME}:6000", "192.168.50.0/24")
