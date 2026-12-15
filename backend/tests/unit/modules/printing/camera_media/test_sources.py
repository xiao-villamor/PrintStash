"""A camera source reaches the gateway or the camera only at a pinned, allowed address."""

import json
from collections.abc import AsyncIterator

import httpx
import pytest

from app.db.models.cameras import CameraHardware, CameraKind, CameraTranscode
from app.modules.printing.camera_media import network, sources
from app.modules.printing.camera_media.gateway import GatewayStreams
from app.modules.printing.camera_media.network import CameraUnavailable
from app.modules.printing.camera_media.sources import CameraSource

LAN = "192.168.0.0/16"
GATEWAY = "http://127.0.0.1:1984"
JPEG = b"\xff\xd8\xffframe\xff\xd9"


class _Body(httpx.AsyncByteStream):
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.data


def _upstream(
    monkeypatch: pytest.MonkeyPatch, reply: httpx.Response | None = None
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method != "GET":
            return httpx.Response(200)
        return reply or httpx.Response(200, stream=_Body(JPEG))

    monkeypatch.setattr(
        network, "pinned_transport", lambda _: httpx.MockTransport(handler)
    )
    return requests


async def _snapshot(source: CameraSource, *, gateway_url: str = GATEWAY) -> bytes:
    frame = await sources.snapshot(
        source,
        networks=LAN,
        gateway_url=gateway_url,
        name="cam-1",
        registry=GatewayStreams(),
    )
    return frame.data


class TestPinnedGatewaySource:
    @pytest.mark.asyncio
    async def test_replaces_inline_credentials_with_the_stored_basic_credential(
        self,
    ) -> None:
        source = CameraSource(
            CameraKind.GATEWAY,
            url="http://old:pw@192.168.10.5:8080/live?x=1",
            credential=json.dumps(["basic", "cam user", "p@ss"]),
        )

        pinned = await sources._pinned_gateway_source(source, LAN)  # pyright: ignore[reportPrivateUsage]

        assert pinned == "http://cam%20user:p%40ss@192.168.10.5:8080/live?x=1"

    @pytest.mark.asyncio
    async def test_adds_the_default_port_for_a_bambu_rtsp_source(self) -> None:
        source = CameraSource(
            CameraKind.GATEWAY, url="rtsps://192.168.10.5/streaming/live/1"
        )

        pinned = await sources._pinned_gateway_source(source, LAN)  # pyright: ignore[reportPrivateUsage]

        assert pinned == "rtsps://192.168.10.5:322/streaming/live/1"

    @pytest.mark.parametrize(
        ("transcode", "options"),
        [(CameraTranscode.NONE, "#video=copy"), (CameraTranscode.H264, "#video=h264")],
        ids=["copy", "transcode"],
    )
    @pytest.mark.asyncio
    async def test_gives_ffmpeg_an_explicit_video_codec(
        self, transcode: CameraTranscode, options: str
    ) -> None:
        source = CameraSource(
            CameraKind.GATEWAY,
            url="ffmpeg:rtsp://192.168.10.5:554/live",
            transcode=transcode,
        )

        pinned = await sources._pinned_gateway_source(source, LAN)  # pyright: ignore[reportPrivateUsage]

        assert pinned == f"ffmpeg:rtsp://192.168.10.5:554/live{options}"

    @pytest.mark.asyncio
    async def test_refuses_a_gateway_camera_without_a_source(self) -> None:
        with pytest.raises(CameraUnavailable, match="camera_source_missing"):
            await sources._pinned_gateway_source(CameraSource(CameraKind.GATEWAY), LAN)  # pyright: ignore[reportPrivateUsage]

    @pytest.mark.asyncio
    async def test_refuses_a_source_outside_the_allowed_networks(self) -> None:
        source = CameraSource(CameraKind.GATEWAY, url="rtsp://10.1.2.3:554/live")

        with pytest.raises(CameraUnavailable, match="camera_unsafe_target"):
            await sources._pinned_gateway_source(source, LAN)  # pyright: ignore[reportPrivateUsage]


class TestTranscodeOptions:
    def test_copies_video_without_transcoding(self) -> None:
        assert (
            sources._transcode_options(CameraTranscode.NONE, CameraHardware.VAAPI) == ""
        )  # pyright: ignore[reportPrivateUsage]

    def test_transcodes_in_software_without_hardware(self) -> None:
        assert (
            sources._transcode_options(CameraTranscode.MJPEG, CameraHardware.NONE)  # pyright: ignore[reportPrivateUsage]
            == "#video=mjpeg"
        )


class TestGatewaySnapshot:
    @pytest.mark.asyncio
    async def test_registers_a_derived_stream_for_a_transcoded_camera(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        requests = _upstream(monkeypatch)
        source = CameraSource(
            CameraKind.GATEWAY,
            url="rtsp://192.168.10.5:554/live",
            transcode=CameraTranscode.MJPEG,
        )

        assert await _snapshot(source) == JPEG
        registrations = [dict(r.url.params) for r in requests if r.method == "PATCH"]
        assert registrations == [
            {"name": "cam-1", "src": "rtsp://192.168.10.5:554/live"},
            {"name": "cam-1-video", "src": "ffmpeg:cam-1#video=mjpeg"},
        ]
        frame = next(r for r in requests if r.method == "GET")
        assert frame.url.params["src"] == "cam-1-video"

    @pytest.mark.asyncio
    async def test_refuses_a_gateway_camera_without_a_gateway(self) -> None:
        source = CameraSource(CameraKind.GATEWAY, url="rtsp://192.168.10.5:554/live")

        with pytest.raises(CameraUnavailable, match="camera_gateway_unconfigured"):
            await _snapshot(source, gateway_url="")

    @pytest.mark.asyncio
    async def test_reports_a_registration_the_gateway_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500 if request.method == "PATCH" else 200)

        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(handler)
        )
        source = CameraSource(CameraKind.GATEWAY, url="rtsp://192.168.10.5:554/live")

        with pytest.raises(
            CameraUnavailable, match="camera_gateway_registration_failed"
        ):
            await _snapshot(source)


class TestDirectSnapshot:
    @pytest.mark.asyncio
    async def test_reads_one_frame_from_an_mjpeg_camera(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        length = str(len(JPEG)).encode()
        body = (
            b"--cam\r\nContent-Length: "
            + length
            + b"\r\n\r\n"
            + JPEG
            + b"\r\n--cam\r\n"
        )
        _upstream(
            monkeypatch,
            httpx.Response(
                200,
                headers={"Content-Type": "multipart/x-mixed-replace; boundary=cam"},
                stream=_Body(body),
            ),
        )
        source = CameraSource(CameraKind.MJPEG, url="http://192.168.10.2/stream")

        assert await _snapshot(source) == JPEG

    @pytest.mark.asyncio
    async def test_reports_an_mjpeg_stream_that_closes_before_a_frame(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _upstream(
            monkeypatch,
            httpx.Response(
                200,
                headers={"Content-Type": "multipart/x-mixed-replace; boundary=cam"},
                stream=_Body(b"--cam--\r\n"),
            ),
        )
        source = CameraSource(CameraKind.MJPEG, url="http://192.168.10.2/stream")

        with pytest.raises(CameraUnavailable, match="camera_stream_ended"):
            await _snapshot(source)

    @pytest.mark.asyncio
    async def test_refuses_a_camera_without_any_address(self) -> None:
        with pytest.raises(CameraUnavailable, match="camera_source_missing"):
            await _snapshot(CameraSource(CameraKind.MOONRAKER_WEBCAM))

    @pytest.mark.asyncio
    async def test_refuses_a_chamber_without_the_printer_connection(self) -> None:
        source = CameraSource(CameraKind.BAMBU_CHAMBER, url="https://192.168.10.7:6000")

        with pytest.raises(
            CameraUnavailable, match="camera_printer_connection_missing"
        ):
            await _snapshot(source)
