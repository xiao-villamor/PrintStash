"""An HTTP monitor may borrow the caller's connection pool for repeated polls."""

from __future__ import annotations

from types import TracebackType

import httpx
import pytest
from printstash_core.printers.duet import DuetClient
from printstash_core.printers.flashforge import FlashForgeClient
from printstash_core.printers.raise3d import Raise3DClient
from printstash_core.printers.ultimaker import UltiMakerClient
from printstash_core_testkit import (
    mock_duet,
    mock_flashforge,
    mock_raise3d,
    mock_ultimaker,
    start_server,
)


class ConnectionPool(httpx.AsyncHTTPTransport):
    closed = False

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> None:
        self.closed = True
        await super().__aexit__(exc_type, exc_value, traceback)

    async def aclose(self) -> None:
        self.closed = True
        await super().aclose()


@pytest.mark.asyncio
class TestMonitoring:
    @pytest.mark.parametrize(
        "device,client,credentials",
        [
            (mock_duet, DuetClient, {}),
            (
                mock_flashforge,
                FlashForgeClient,
                {"serial": "TEST-5M", "check_code": "test-code"},
            ),
            (mock_raise3d, Raise3DClient, {"password": "test-password"}),
            (mock_ultimaker, UltiMakerClient, {}),
        ],
        ids=["duet", "flashforge", "raise3d", "ultimaker"],
    )
    async def test_leaves_the_callers_transport_open(self, device, client, credentials):
        server = start_server(device.printing_device())
        try:
            pool = ConnectionPool(trust_env=False)
            try:
                monitor = client(server.base_url, transport=pool, **credentials)
                for _ in range(2):
                    assert (await monitor.query_snapshot()).state == "printing"
                    assert not pool.closed
            finally:
                await pool.aclose()
        finally:
            server.stop()
