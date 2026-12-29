"""Only a ``.local`` name changes the address a client dials.

The servers are real sockets on loopback and the names resolve nowhere, so a connection
that arrives proves the lookup was used.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator

import httpx
import pytest
from websockets.asyncio.server import serve

from printstash_core.printers import dialing


@pytest.fixture
def looked_up() -> Iterator[list[str]]:
    asked: list[str] = []

    def lookup(name: str) -> str | None:
        asked.append(name)
        return "127.0.0.1" if name.lower().startswith("mk4") else None

    dialing.use_local_names(lookup)
    yield asked
    dialing.use_local_names(None)


async def _http_answer(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    request = await reader.readuntil(b"\r\n\r\n")
    host = next(
        line for line in request.split(b"\r\n") if line.lower().startswith(b"host:")
    )
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(host) + host)
    await writer.drain()
    writer.close()


class TestDialHost:
    @pytest.mark.parametrize(
        "host",
        ["192.168.1.5", "fe80::1", "octopi.lan", "octopi", "local", "mk4.local.lan"],
    )
    def test_leaves_any_other_host_alone(self, looked_up, host):
        assert dialing.dial_host(host) == host
        assert looked_up == []

    @pytest.mark.parametrize("host", ["mk4.local", "MK4.LOCAL", "mk4.local."])
    def test_finds_a_local_name(self, looked_up, host):
        assert dialing.dial_host(host) == "127.0.0.1"

    def test_leaves_an_unanswered_name_to_the_system(self, looked_up):
        assert dialing.dial_host("absent.local") == "absent.local"
        assert looked_up == ["absent.local"]

    def test_leaves_every_name_to_the_system_without_a_lookup(self):
        assert dialing.dial_host("mk4.local") == "mk4.local"


class TestHttpClient:
    @pytest.mark.asyncio
    async def test_keeps_the_name_in_the_request(self, looked_up):
        server = await asyncio.start_server(_http_answer, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server, dialing.http_client(trust_env=False) as client:
            answer = await client.get(f"http://mk4.local:{port}/")

        assert answer.text.lower() == f"host: mk4.local:{port}"

    @pytest.mark.asyncio
    async def test_fails_when_nobody_knows_the_name(self, looked_up, monkeypatch):
        def unknown(*_args: object, **_kwargs: object) -> None:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

        monkeypatch.setattr(socket, "getaddrinfo", unknown)
        async with dialing.http_client(trust_env=False) as client:
            with pytest.raises(httpx.ConnectError):
                await client.get("http://absent.local/")

    @pytest.mark.asyncio
    async def test_uses_a_given_transport_as_it_is(self, looked_up):
        transport = httpx.MockTransport(lambda _request: httpx.Response(204))
        async with dialing.http_client(transport=transport) as client:
            answer = await client.get("http://mk4.local/")

        assert answer.status_code == 204
        assert looked_up == []


class TestPrinterWebsocket:
    @pytest.mark.asyncio
    async def test_keeps_the_name_in_the_handshake(self, looked_up, monkeypatch):
        monkeypatch.setenv("http_proxy", "http://192.0.2.1:3128")
        hosts: list[str] = []

        async def greet(connection) -> None:
            hosts.append(connection.request.headers["Host"])
            await connection.send("ready")

        async with serve(greet, "127.0.0.1", 0) as server:
            port = next(iter(server.sockets)).getsockname()[1]
            url = f"ws://mk4.local:{port}/websocket"
            async with dialing.printer_websocket(url) as opened:
                greeting = await opened.recv()

        assert greeting == "ready"
        assert hosts == [f"mk4.local:{port}"]
