"""Look for known printers on the addresses the owner chose.

One slow, narrow question per port: no credentials, no commands, no redirects, and no
report about a machine that is not a printer PrintStash can add.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from ..models import ProviderId
from . import signatures
from .models import PrinterSighting, Report
from .signatures import Answer

WEB_PORT = 80
OCTOPRINT_PORT = 5000
MOONRAKER_PORT = 7125
CREALITY_PORT = 9999

CONNECTIONS = 32
CONNECT_SECONDS = 0.5
ANSWER_SECONDS = 2.0
_MAX_BODY = 64 * 1024
_CREALITY_FRAMES = 3

Dial = Callable[[str, int], tuple[str, int]]


def _direct(host: str, port: int) -> tuple[str, int]:
    return host, port


@dataclass(frozen=True)
class _Prober:
    client: httpx.AsyncClient
    dial: Dial

    async def _read(self, host: str, port: int, path: str) -> Answer | None:
        """One GET. ``None`` when the port is closed or the answer is unusable."""
        to_host, to_port = self.dial(host, port)
        try:
            async with (
                asyncio.timeout(CONNECT_SECONDS + ANSWER_SECONDS),
                self.client.stream(
                    "GET",
                    f"http://{to_host}:{to_port}{path}",
                    headers={"Host": f"{host}:{port}"},
                ) as response,
            ):
                body = bytearray()
                async for chunk in response.aiter_bytes(_MAX_BODY):
                    body += chunk
                    if len(body) > _MAX_BODY:
                        return None
                return Answer(response.status_code, response.headers, bytes(body))
        except httpx.HTTPError, httpx.InvalidURL, TimeoutError, UnicodeError:
            return None

    async def _web(self, host: str) -> PrinterSighting | None:
        version = await self._read(host, WEB_PORT, "/api/version")
        if version is None:
            return None
        found = signatures.prusalink(
            host, WEB_PORT, version
        ) or signatures.octoprint_version(host, WEB_PORT, version)
        if found is not None:
            return found
        if version.status in (401, 403):
            return await self._appkeys(host, WEB_PORT)
        printer = await self._read(host, WEB_PORT, "/api/v1/printer")
        if printer is None:
            return None
        return signatures.ultimaker(host, WEB_PORT, printer)

    async def _appkeys(self, host: str, port: int) -> PrinterSighting | None:
        answer = await self._read(host, port, "/plugin/appkeys/probe")
        if answer is None:
            return None
        return signatures.octoprint_appkeys(host, port, answer)

    async def _octoprint(self, host: str) -> PrinterSighting | None:
        version = await self._read(host, OCTOPRINT_PORT, "/api/version")
        if version is None:
            return None
        return signatures.octoprint_version(
            host, OCTOPRINT_PORT, version
        ) or await self._appkeys(host, OCTOPRINT_PORT)

    async def _moonraker(self, host: str) -> PrinterSighting | None:
        info = await self._read(host, MOONRAKER_PORT, "/server/info")
        found = (
            None if info is None else signatures.moonraker(host, MOONRAKER_PORT, info)
        )
        if found is None:
            return None
        named = await self._read(host, MOONRAKER_PORT, "/printer/info")
        name = None if named is None else signatures.moonraker_hostname(named)
        return found if name is None else replace(found, name=name)

    async def _creality(self, host: str) -> PrinterSighting | None:
        opened = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        opened.setblocking(False)
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                await loop.sock_connect(opened, self.dial(host, CREALITY_PORT))
            async with (
                asyncio.timeout(ANSWER_SECONDS),
                connect(
                    f"ws://{host}:{CREALITY_PORT}",
                    sock=opened,
                    proxy=None,
                    max_size=_MAX_BODY,
                    close_timeout=0.2,
                ) as stream,
            ):
                for _ in range(_CREALITY_FRAMES):
                    found = signatures.creality(
                        host, CREALITY_PORT, await stream.recv()
                    )
                    if found is not None:
                        return found
        except OSError, WebSocketException:
            return None
        finally:
            opened.close()
        return None

    async def host(self, host: str, report: Report) -> None:
        """Ask one machine, a port at a time.

        A machine is one OctoPrint however many ports lead to it, and a Creality
        printer that runs Moonraker is offered as the one that can do more, with the
        setup of its own model when it names one.
        """
        web = await self._web(host)
        if web is not None:
            report(web)
        if web is None or web.provider_id is not ProviderId.OCTOPRINT:
            octoprint = await self._octoprint(host)
            if octoprint is not None:
                report(octoprint)
        moonraker = await self._moonraker(host)
        creality = await self._creality(host)
        if moonraker is not None:
            report(signatures.named_by_creality(moonraker, creality))
        elif creality is not None:
            report(creality)


async def probe_hosts(
    hosts: Iterable[str], report: Report, *, dial: Dial = _direct
) -> None:
    """Ask every host, with at most ``CONNECTIONS`` open at once."""
    pending: Iterator[str] = iter(hosts)
    limits = httpx.Limits(max_connections=CONNECTIONS, max_keepalive_connections=0)
    timeout = httpx.Timeout(ANSWER_SECONDS, connect=CONNECT_SECONDS)
    async with (
        httpx.AsyncClient(
            timeout=timeout, limits=limits, trust_env=False, follow_redirects=False
        ) as client,
        asyncio.TaskGroup() as tasks,
    ):
        prober = _Prober(client, dial)

        async def work() -> None:
            for host in pending:
                await prober.host(host, report)

        for _ in range(CONNECTIONS):
            tasks.create_task(work())
