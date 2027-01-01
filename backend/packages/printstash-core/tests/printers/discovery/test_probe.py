"""The probe asks narrow, anonymous questions and names nothing but printers.

Every machine is a real server on loopback; ``dial`` stands for the network that would
carry ``10.0.0.x`` to it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.responses import RedirectResponse

from printstash_core.printers.discovery import probe
from printstash_core.printers.discovery.models import PrinterSighting
from printstash_core_testkit import (
    mock_creality,
    mock_octoprint,
    mock_printer,
    mock_prusalink,
    mock_ultimaker,
)
from printstash_core_testkit.server import RunningServer, start_server

HOST = "10.0.0.5"


class Lan:
    """Where each imaginary address and port leads."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, int], int] = {}
        self.servers: list[RunningServer] = []

    def add(self, host: str, port: int, app: FastAPI) -> None:
        server = start_server(app)
        self.servers.append(server)
        self.routes[host, port] = server.port

    def dial(self, host: str, port: int) -> tuple[str, int]:
        return "127.0.0.1", self.routes.get((host, port), 1)

    async def search(self, *hosts: str) -> list[PrinterSighting]:
        found: list[PrinterSighting] = []
        await probe.probe_hosts(hosts, found.append, dial=self.dial)
        return found


@pytest.fixture
def lan() -> Iterator[Lan]:
    network = Lan()
    yield network
    for server in network.servers:
        server.stop()


class TestProbeHosts:
    @pytest.mark.asyncio
    async def test_finds_every_family_that_answers_strangers(self, lan):
        lan.add(
            "10.0.0.1",
            80,
            mock_prusalink.create_app(storage_path="/usb", auth_mode="digest")[0],
        )
        lan.add("10.0.0.2", 5000, mock_octoprint.create_app()[0])
        lan.add("10.0.0.3", 7125, mock_printer.create_app()[0])
        lan.add("10.0.0.4", 9999, mock_creality.create_app("finish")[0])
        lan.add("10.0.0.5", 80, mock_ultimaker.create_app()[0])
        lan.add("10.0.0.6", 80, mock_octoprint.create_app(api_key="secret")[0])

        found = await lan.search(*(f"10.0.0.{last}" for last in range(1, 9)))

        assert {(item.provider_id.value, item.address) for item in found} == {
            ("prusalink", "http://10.0.0.1"),
            ("octoprint", "http://10.0.0.2:5000"),
            ("moonraker", "http://10.0.0.3:7125"),
            ("creality_lan", "ws://10.0.0.4:9999"),
            ("ultimaker", "http://10.0.0.5"),
            ("octoprint", "http://10.0.0.6"),
        }

    @pytest.mark.asyncio
    async def test_reports_one_octoprint_behind_two_ports(self, lan):
        lan.add(HOST, 80, mock_octoprint.create_app()[0])
        lan.add(HOST, 5000, mock_octoprint.create_app()[0])

        found = await lan.search(HOST)

        assert [item.address for item in found] == ["http://10.0.0.5"]

    @pytest.mark.asyncio
    async def test_prefers_moonraker_on_a_creality_printer(self, lan):
        lan.add(HOST, 7125, mock_printer.create_app()[0])
        lan.add(HOST, 9999, mock_creality.create_app("finish")[0])

        found = await lan.search(HOST)

        assert [item.provider_id.value for item in found] == ["moonraker"]
        assert found[0].variant is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("trace", "model"),
        [
            ("k2", "Creality K2"),
            ("k2-pro", "Creality K2 Pro"),
            ("k2-plus", "Creality K2 Plus"),
        ],
    )
    async def test_offers_the_k2_setup_when_the_printer_names_its_model(
        self, lan, trace, model
    ):
        app, device = mock_creality.create_app(trace)
        lan.add(HOST, 7125, mock_printer.create_app()[0])
        lan.add(HOST, 9999, app)

        (found,) = await lan.search(HOST)

        assert (found.variant, found.model) == ("creality_k2", model)
        assert found.address == "http://10.0.0.5:7125"
        assert device.commands == 0

    @pytest.mark.asyncio
    async def test_sends_only_anonymous_reads(self, lan):
        seen: list[Request] = []
        app = FastAPI()

        @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
        async def anything(request: Request) -> Response:
            seen.append(request)
            return Response(status_code=403)

        for port in (80, 5000, 7125):
            lan.add(HOST, port, app)

        assert await lan.search(HOST) == []
        assert {request.method for request in seen} == {"GET"}
        assert {request.url.path for request in seen} == {
            "/api/version",
            "/plugin/appkeys/probe",
            "/server/info",
        }
        sent = {name for request in seen for name in request.headers}
        assert sent <= {"host", "accept", "accept-encoding", "connection", "user-agent"}

    @pytest.mark.asyncio
    async def test_sends_nothing_over_the_creality_socket(self, lan):
        app, device = mock_creality.create_app("hi")
        lan.add(HOST, 9999, app)

        assert len(await lan.search(HOST)) == 1
        assert device.commands == 0

    @pytest.mark.asyncio
    async def test_does_not_follow_a_redirect(self, lan):
        target = FastAPI()
        reached: list[str] = []

        @target.get("/{path:path}")
        async def landed(path: str) -> dict[str, str]:
            reached.append(path)
            return {"text": "OctoPrint 1.11.2"}

        lan.add("10.0.0.9", 80, target)
        elsewhere = f"http://127.0.0.1:{lan.routes['10.0.0.9', 80]}/api/version"
        redirecting = FastAPI()

        @redirecting.get("/{path:path}")
        async def move(path: str) -> RedirectResponse:
            return RedirectResponse(elsewhere)

        for port in (80, 5000, 7125):
            lan.add(HOST, port, redirecting)

        assert await lan.search(HOST) == []
        assert reached == []

    @pytest.mark.asyncio
    async def test_abandons_an_oversized_answer(self, lan):
        app = FastAPI()

        @app.get("/{path:path}")
        async def flood(path: str) -> Response:
            return Response(b'{"text": "OctoPrint 1.11.2"}' + b" " * 70_000)

        lan.add(HOST, 5000, app)

        assert await lan.search(HOST) == []

    @pytest.mark.asyncio
    async def test_gives_up_on_a_machine_that_never_answers(self, lan, monkeypatch):
        monkeypatch.setattr(probe, "ANSWER_SECONDS", 0.2)
        app = FastAPI()

        @app.get("/{path:path}")
        async def hang(path: str) -> None:
            await asyncio.sleep(1)

        @app.websocket("/")
        async def silent(socket: WebSocket) -> None:
            await socket.accept()
            await asyncio.sleep(1)

        for port in (80, 5000, 7125, 9999):
            lan.add(HOST, port, app)

        async with asyncio.timeout(5):
            assert await lan.search(HOST) == []

    @pytest.mark.asyncio
    async def test_never_opens_more_connections_than_the_limit(self, lan):
        active = peak = 0
        app = FastAPI()

        @app.get("/{path:path}")
        async def slow(path: str) -> dict[str, str]:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            active -= 1
            return {}

        hosts = [f"10.0.0.{last}" for last in range(1, 101)]
        lan.add(hosts[0], 80, app)
        for host in hosts:
            lan.routes[host, 80] = lan.routes[hosts[0], 80]

        assert await lan.search(*hosts) == []
        assert 1 < peak <= probe.CONNECTIONS

    @pytest.mark.asyncio
    async def test_drops_a_web_page_that_closes_before_it_says_what_it_is(self, lan):
        app = FastAPI()

        @app.get("/api/version")
        async def version() -> Response:
            return Response(status_code=404)

        @app.get("/api/v1/printer")
        async def flood() -> Response:
            return Response(b" " * 70_000)

        lan.add(HOST, 80, app)

        assert await lan.search(HOST) == []

    @pytest.mark.asyncio
    async def test_drops_a_guarded_page_without_the_octoprint_probe(self, lan):
        app = FastAPI()

        @app.get("/api/version")
        async def version() -> Response:
            return Response(status_code=403)

        @app.get("/plugin/appkeys/probe")
        async def flood() -> Response:
            return Response(b" " * 70_000)

        lan.add(HOST, 80, app)

        assert await lan.search(HOST) == []

    @pytest.mark.asyncio
    async def test_drops_a_creality_socket_that_never_names_a_printer(self, lan):
        app = FastAPI()

        @app.websocket("/")
        async def chatter(opened: WebSocket) -> None:
            await opened.accept()
            for _ in range(5):
                await opened.send_text("{}")

        lan.add(HOST, 9999, app)

        assert await lan.search(HOST) == []

    @pytest.mark.asyncio
    async def test_asks_the_address_itself_by_default(self, monkeypatch):
        server = start_server(mock_octoprint.create_app()[0])
        monkeypatch.setattr(probe, "OCTOPRINT_PORT", server.port)
        for name in ("WEB_PORT", "MOONRAKER_PORT", "CREALITY_PORT"):
            monkeypatch.setattr(probe, name, 1)
        found: list[PrinterSighting] = []
        try:
            await probe.probe_hosts(["127.0.0.1"], found.append)
        finally:
            server.stop()

        assert [item.address for item in found] == [f"http://127.0.0.1:{server.port}"]
