"""An administrator behind a container bridge finds a printer and adds it.

The printers are emulators on real sockets. ``dial`` stands for the home network that
would carry ``192.168.1.x`` to them.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from ipaddress import IPv4Network

import pytest
from printstash_core.printers.discovery import Report
from printstash_core.printers.discovery.interfaces import NetworkMode
from printstash_core.printers.discovery.probe import probe_hosts
from printstash_core_testkit import mock_octoprint, mock_printer

from app.modules.printing.discovery import network
from tests.fakes.server import RunningServer, start_server

URL = "/api/v1/printer-discovery"
KEY = "octoprint-key"
VORON, OCTOPI = "192.168.1.40", "192.168.1.41"


class BridgedNetwork(network.SystemNetwork):
    """A container whose host forwards to a home network of emulators."""

    def __init__(self, routes: dict[tuple[str, int], int]) -> None:
        self.routes = routes

    def mode(self) -> NetworkMode:
        return NetworkMode.BRIDGE

    def own_range(self) -> IPv4Network | None:
        return None

    def owns(self, host: str) -> bool:
        return False

    async def probe(self, hosts: Iterable[str], report: Report) -> None:
        await probe_hosts(
            hosts,
            report,
            dial=lambda host, port: ("127.0.0.1", self.routes.get((host, port), 1)),
        )


@pytest.fixture
def octoprint() -> Iterator[RunningServer]:
    server = start_server(mock_octoprint.create_app(api_key=KEY)[0])
    yield server
    server.stop()


@pytest.fixture
def home(octoprint: RunningServer) -> Iterator[None]:
    voron = start_server(mock_printer.create_app()[0])
    network.bind(
        BridgedNetwork({(VORON, 7125): voron.port, (OCTOPI, 5000): octoprint.port})
    )
    yield
    voron.stop()


class TestPrinterDiscovery:
    @pytest.mark.asyncio
    async def test_offers_a_printer_until_it_is_added(
        self, api, superuser_headers, work_engine, home, octoprint
    ):
        headers = superuser_headers | {"Host": "192.168.1.10:3000"}
        offered = (await api.get(URL, headers=headers)).json()
        assert offered["network_mode"] == "bridge"

        started = await api.post(
            f"{URL}/scan", json={"range": offered["suggested_range"]}, headers=headers
        )
        assert started.status_code == 202, started.text
        work_engine.drain()

        found = (await api.get(URL, headers=headers)).json()
        assert {(item["provider"], item["address"]) for item in found["printers"]} == {
            ("moonraker", f"http://{VORON}:7125"),
            ("octoprint", f"http://{OCTOPI}:5000"),
        }
        assert found["settings"]["ranges"] == ["192.168.1.0/24"]

        draft = {
            "name": "Shelf",
            "provider": "octoprint",
            "octoprint_url": octoprint.base_url,
        }
        results = [
            (
                await api.post(
                    "/api/v1/printers/connection-test",
                    json=draft | {"octoprint_api_key": key},
                    headers=headers,
                )
            ).json()
            for key in ("wrong", KEY)
        ]
        assert [result["ok"] for result in results] == [False, True]

        added = await api.post(
            "/api/v1/printers",
            json=draft
            | {"octoprint_url": f"http://{OCTOPI}:5000", "octoprint_api_key": KEY},
            headers=headers,
        )
        assert added.status_code == 201, added.text
        left = (await api.get(URL, headers=headers)).json()
        assert [item["host"] for item in left["printers"]] == [VORON]
