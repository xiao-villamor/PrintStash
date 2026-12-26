"""A monitor must never send a different integration's credentials or poll after a stop."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from printstash_core.printers.creality_lan import CrealityLanClient
from printstash_core.printers.duet import DuetClient
from printstash_core.printers.flashforge import FlashForgeClient
from printstash_core.printers.models import OctoPrintConfig, ProviderError
from printstash_core.printers.monitoring import MonitoringClient, poll_transport
from printstash_core.printers.raise3d import Raise3DClient
from printstash_core.printers.ultimaker import UltiMakerClient

PRINTER = "http://device.test"


def no_traffic(*args: object, **kwargs: object) -> Any:
    pytest.fail("A stopped or misconfigured client tried to connect")


@pytest.mark.asyncio
class TestMonitoring:
    async def test_isolates_unshared_pools(self) -> None:
        async with poll_transport(None) as first, poll_transport(None) as second:
            assert isinstance(first, httpx.AsyncHTTPTransport)
            assert isinstance(second, httpx.AsyncHTTPTransport)
            assert first is not second

    @pytest.mark.parametrize(
        "client",
        [
            FlashForgeClient(
                PRINTER,
                serial="test",
                check_code="code",
                transport=httpx.MockTransport(no_traffic),
            ),
            DuetClient(PRINTER, transport=httpx.MockTransport(no_traffic)),
            Raise3DClient(
                PRINTER, password="example", transport=httpx.MockTransport(no_traffic)
            ),
            UltiMakerClient(PRINTER, transport=httpx.MockTransport(no_traffic)),
            CrealityLanClient("ws://device.test", websocket_connector=no_traffic),
        ],
        ids=["flashforge", "duet", "raise3d", "ultimaker", "creality"],
    )
    async def test_refuses_a_foreign_connection(self, client: MonitoringClient) -> None:
        client.config = OctoPrintConfig(PRINTER, "other-secret")
        with pytest.raises(ProviderError) as error:
            await client.info()
        assert error.value.code == "provider_config_mismatch"
        assert "other-secret" not in repr(error.value)

    async def test_skips_poll_when_stopped(self) -> None:
        stop = asyncio.Event()
        stop.set()
        client = DuetClient(PRINTER, transport=httpx.MockTransport(no_traffic))
        await client.subscribe_status(no_traffic, stop_event=stop)

    async def test_stops_during_poll_interval(self) -> None:
        reports = []
        stop = asyncio.Event()

        def detail(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"code": 0, "detail": {"status": "ready"}})

        client = FlashForgeClient(
            PRINTER,
            serial="test",
            check_code="code",
            transport=httpx.MockTransport(detail),
        )

        async def receive(report: dict[str, Any]) -> None:
            reports.append(report["print_stats"]["state"])
            asyncio.get_running_loop().call_soon(stop.set)

        async with asyncio.timeout(1):
            await client.subscribe_status(receive, stop_event=stop)
        assert reports == ["standby"]
