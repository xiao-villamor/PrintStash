"""An administrator behind a container bridge finds a printer and adds it.

The key of an OctoPrint is typed, or obtained by pressing Allow in OctoPrint.

The printers are emulators on real sockets. ``dial`` stands for the home network that
would carry ``192.168.1.x`` to them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Iterator
from ipaddress import IPv4Network

import httpx
import pytest
from printstash_core.printers.discovery import Report
from printstash_core.printers.discovery.interfaces import NetworkMode
from printstash_core.printers.discovery.probe import probe_hosts
from printstash_core_testkit import mock_creality, mock_octoprint, mock_printer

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


@pytest.fixture
def k2() -> Iterator[RunningServer]:
    moonraker = start_server(mock_printer.create_app(profile="creality_k2")[0])
    screen = start_server(mock_creality.create_app("k2-plus")[0])
    network.bind(
        BridgedNetwork({(VORON, 7125): moonraker.port, (VORON, 9999): screen.port})
    )
    yield moonraker
    screen.stop()
    moonraker.stop()


class TestPrinterDiscovery:
    @pytest.mark.asyncio
    async def test_adds_a_found_k2_with_its_own_setup(
        self, api, superuser_headers, work_engine, k2
    ):
        headers = superuser_headers
        started = await api.post(
            f"{URL}/scan", json={"range": "192.168.1.0/24"}, headers=headers
        )
        assert started.status_code == 202, started.text
        work_engine.drain()

        (found,) = (await api.get(URL, headers=headers)).json()["printers"]
        assert (found["provider"], found["variant"], found["model"]) == (
            "moonraker",
            "creality_k2",
            "Creality K2 Plus",
        )
        draft = {
            "name": "K2",
            "provider": found["provider"],
            "provider_variant": found["variant"],
            "model_name": found["model"],
            "moonraker_url": k2.base_url,
        }
        tested = await api.post(
            "/api/v1/printers/connection-test", json=draft, headers=headers
        )
        added = await api.post("/api/v1/printers", json=draft, headers=headers)

        assert tested.json() == {"ok": True, "code": None}
        assert added.status_code == 201, added.text
        assert added.json()["provider_variant"] == "creality_k2"
        assert added.json()["capabilities"]["can_start"] is True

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

    @pytest.mark.asyncio
    async def test_adds_an_octoprint_that_allowed_a_key(
        self, api, superuser_headers, octoprint
    ):
        headers = superuser_headers
        keys = "/api/v1/octoprint-key-requests"
        target = {"address": octoprint.base_url}
        support = await api.post(f"{keys}/support", json=target, headers=headers)
        assert support.json() == {"supported": True}

        asked = await api.post(keys, json=target, headers=headers)
        assert asked.status_code == 201, asked.text
        assert asked.json().keys() == {"id"}
        request_id = asked.json()["id"]

        waiting = asyncio.create_task(
            api.post(f"{keys}/{request_id}/wait", headers=headers)
        )
        await asyncio.sleep(0.2)
        assert not waiting.done()
        async with httpx.AsyncClient(base_url=octoprint.base_url) as owner:
            allowed = await owner.post("/emulator/keys/allow")
        assert allowed.json() == {"decided": 1}
        assert (await waiting).json() == {"state": "allowed"}

        draft = {
            "name": "Shelf",
            "provider": "octoprint",
            "octoprint_url": octoprint.base_url,
            "octoprint_key_request": request_id,
        }
        tested = await api.post(
            "/api/v1/printers/connection-test", json=draft, headers=headers
        )
        assert tested.json() == {"ok": True, "code": None}
        added = await api.post("/api/v1/printers", json=draft, headers=headers)
        assert added.status_code == 201, added.text

        printer_id = added.json()["id"]
        diagnosed = await api.get(
            f"/api/v1/printers/{printer_id}/diagnostics", headers=headers
        )
        assert all(check["ok"] for check in diagnosed.json()["checks"])
        used = await api.post(f"{keys}/{request_id}/wait", headers=headers)
        assert used.status_code == 404
