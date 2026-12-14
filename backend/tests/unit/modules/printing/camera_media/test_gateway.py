"""A gateway stream stays registered while used and is removed by its last user."""

import httpx
import pytest

from app.modules.printing.camera_media.gateway import GatewayStreams

ROOT = "http://127.0.0.1:1984"


def _client(
    requests: list[tuple[str, str]], *, delete_fails: bool = False
) -> httpx.AsyncClient:
    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            (
                request.method,
                request.url.params.get("name") or request.url.params["src"],
            )
        )
        if request.method == "DELETE" and delete_fails:
            raise httpx.ConnectError("gateway restarted")
        return httpx.Response(200)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class TestGatewayStreams:
    @pytest.mark.asyncio
    async def test_registers_once_for_overlapping_users(self) -> None:
        requests: list[tuple[str, str]] = []
        registry = GatewayStreams()
        streams = {
            "cam": "rtsp://192.168.10.5/live",
            "cam-video": "ffmpeg:cam#video=mjpeg",
        }

        async with _client(requests) as client:
            async with registry.acquire(client, ROOT, "127.0.0.1", streams):
                async with registry.acquire(client, ROOT, "127.0.0.1", streams):
                    pass

        assert requests == [
            ("PATCH", "cam"),
            ("PATCH", "cam-video"),
            ("DELETE", "cam-video"),
            ("DELETE", "cam"),
        ]

    @pytest.mark.asyncio
    async def test_forgets_a_registration_the_gateway_could_not_delete(self) -> None:
        requests: list[tuple[str, str]] = []
        registry = GatewayStreams()
        streams = {"cam": "rtsp://192.168.10.5/live"}

        async with _client(requests, delete_fails=True) as client:
            async with registry.acquire(client, ROOT, "127.0.0.1", streams):
                pass
            async with registry.acquire(client, ROOT, "127.0.0.1", streams):
                pass

        assert [method for method, _ in requests] == [
            "PATCH",
            "DELETE",
            "PATCH",
            "DELETE",
        ]
