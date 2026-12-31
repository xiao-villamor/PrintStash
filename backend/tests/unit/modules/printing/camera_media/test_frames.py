"""Only a bounded, well-framed JPEG or PNG leaves an upstream camera response."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest

from app.modules.printing.camera_media.frames import Frame, image_frame, mjpeg_frames
from app.modules.printing.camera_media.network import CameraUnavailable

JPEG = b"\xff\xd8\xffcamera\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\nimage-dataIEND\xaeB\x60\x82"
MULTIPART = "multipart/x-mixed-replace; boundary=cam"


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, data: bytes, size: int = 5) -> None:
        self.data = data
        self.size = size

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for offset in range(0, len(self.data), self.size):
            yield self.data[offset : offset + self.size]


def _stream(
    body: bytes, *, content_type: str = MULTIPART, **headers: str
) -> httpx.Response:
    return httpx.Response(
        200, headers={"Content-Type": content_type, **headers}, stream=_Chunks(body)
    )


async def _frames(response: httpx.Response) -> list[bytes]:
    return [frame.data async for frame in mjpeg_frames(response)]


async def _refusal(response: httpx.Response) -> str:
    with pytest.raises(CameraUnavailable) as refused:
        await _frames(response)
    return str(refused.value)


class TestImageFrame:
    def test_accepts_a_complete_png(self) -> None:
        assert image_frame(PNG).media_type == "image/png"

    def test_refuses_a_png_where_only_jpeg_is_allowed(self) -> None:
        with pytest.raises(CameraUnavailable, match="camera_invalid_image"):
            image_frame(PNG, jpeg_only=True)

    def test_refuses_a_truncated_jpeg(self) -> None:
        with pytest.raises(CameraUnavailable, match="camera_invalid_image"):
            image_frame(JPEG[:-1])


class TestMultipartEncoding:
    def test_frames_one_part_with_its_capture_time(self) -> None:
        frame = Frame(JPEG, "image/jpeg", datetime(2026, 12, 14, tzinfo=UTC))

        assert frame.multipart() == (
            b"--printstash-frame\r\nContent-Type: image/jpeg\r\n"
            b"Content-Length: " + str(len(JPEG)).encode() + b"\r\n"
            b"X-Captured-At: 2026-12-14T00:00:00+00:00\r\n\r\n" + JPEG + b"\r\n"
        )


class TestMjpegFrames:
    @pytest.mark.asyncio
    async def test_reads_length_delimited_parts_until_the_closing_boundary(
        self,
    ) -> None:
        part = b"Content-Length: " + str(len(JPEG)).encode() + b"\r\n\r\n" + JPEG
        body = b"--cam\r\n" + part + b"\r\n--cam\r\n" + part + b"\r\n--cam--\r\n"

        assert await _frames(_stream(body)) == [JPEG, JPEG]

    @pytest.mark.asyncio
    async def test_reads_a_part_without_a_length_up_to_the_next_boundary(self) -> None:
        body = (
            b"--cam\r\nContent-Type: image/jpeg\r\nX-Timestamp: 1\r\n\r\n"
            + JPEG
            + b"\r\n--cam--\r\n"
        )

        assert await _frames(_stream(body)) == [JPEG]

    @pytest.mark.parametrize(
        "response",
        [
            httpx.Response(503, headers={"Content-Type": MULTIPART}),
            _stream(b"", **{"Content-Encoding": "gzip"}),
        ],
        ids=["status", "encoded"],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_response_it_cannot_read_as_sent(
        self, response: httpx.Response
    ) -> None:
        assert await _refusal(response) == "camera_bad_response"

    @pytest.mark.parametrize(
        "content_type",
        [
            "image/jpeg",
            "multipart/x-mixed-replace",
            "multipart/x-mixed-replace; boundary=" + "b" * 71,
        ],
        ids=["not-multipart", "no-boundary", "long-boundary"],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_stream_without_a_usable_boundary(
        self, content_type: str
    ) -> None:
        response = _stream(b"--cam\r\n", content_type=content_type)

        assert await _refusal(response) == "camera_invalid_stream_type"

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            (b"--cam junk\r\n", "camera_invalid_stream_boundary"),
            (b"--cam\r\nContent-Length: 12x\r\n\r\n", "camera_invalid_stream_length"),
            (b"--cam\r\nContent-Length: 0\r\n\r\n", "camera_frame_too_large"),
            (
                b"--cam\r\nContent-Length: 999999999\r\n\r\n",
                "camera_invalid_stream_length",
            ),
            (
                b"--cam\r\nContent-Length: 11\r\n\r\n" + JPEG + b"\r\n--other",
                "camera_invalid_stream_boundary",
            ),
            (b"--cam\r\nContent-Type: image/jpeg\r\n", "camera_stream_ended"),
            (b"x" * 9000, "camera_stream_part_too_large"),
        ],
        ids=[
            "trailer",
            "length-text",
            "length-zero",
            "length-digits",
            "next-boundary",
            "ended",
            "preamble",
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_malformed_part(self, body: bytes, reason: str) -> None:
        assert await _refusal(_stream(body)) == reason
