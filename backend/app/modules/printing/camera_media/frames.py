"""Extract and reframe bounded images from upstream HTTP responses."""

from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from email.message import Message

import httpx

from app.core.time import utcnow
from app.modules.printing.camera_media.network import CameraUnavailable

MAX_FRAME_BYTES = 5 * 1024 * 1024
MAX_HEADER_BYTES = 8192
MJPEG_TYPE = "multipart/x-mixed-replace; boundary=printstash-frame"


@dataclass(frozen=True)
class Frame:
    data: bytes
    media_type: str
    captured_at: datetime

    def multipart(self) -> bytes:
        headers = (
            "--printstash-frame\r\n"
            f"Content-Type: {self.media_type}\r\n"
            f"Content-Length: {len(self.data)}\r\n"
            f"X-Captured-At: {self.captured_at.isoformat()}\r\n\r\n"
        )
        return headers.encode("ascii") + self.data + b"\r\n"


def image_frame(data: bytes, *, jpeg_only: bool = False) -> Frame:
    if data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"):
        return Frame(data, "image/jpeg", utcnow())
    if (
        not jpeg_only
        and data.startswith(b"\x89PNG\r\n\x1a\n")
        and data.endswith(b"IEND\xaeB\x60\x82")
    ):
        return Frame(data, "image/png", utcnow())
    raise CameraUnavailable("camera_invalid_image")


class _StreamReader:
    def __init__(self, chunks: AsyncIterator[bytes]) -> None:
        self.chunks = chunks
        self.buffer = bytearray()

    async def _fill(self) -> None:
        chunk = await anext(self.chunks, None)
        if chunk is None:
            raise CameraUnavailable("camera_stream_ended")
        self.buffer.extend(chunk)

    def _take(self, length: int, skip: int = 0) -> bytes:
        data = bytes(self.buffer[:length])
        del self.buffer[: length + skip]
        return data

    async def until(self, marker: bytes, max_bytes: int) -> bytes:
        scan_from = 0
        while True:
            index = self.buffer.find(marker, scan_from)
            if 0 <= index <= max_bytes:
                return self._take(index, len(marker))
            if index >= 0 or len(self.buffer) >= max_bytes + len(marker):
                raise CameraUnavailable("camera_stream_part_too_large")
            scan_from = max(0, len(self.buffer) - len(marker) + 1)
            await self._fill()

    async def exactly(self, length: int) -> bytes:
        while len(self.buffer) < length:
            await self._fill()
        return self._take(length)


async def mjpeg_frames(response: httpx.Response) -> AsyncGenerator[Frame]:
    if (
        response.status_code != 200
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        raise CameraUnavailable("camera_bad_response")

    content = Message()
    content["content-type"] = response.headers.get("content-type", "")
    boundary = content.get_boundary()
    if content.get_content_type() != "multipart/x-mixed-replace" or not boundary:
        raise CameraUnavailable("camera_invalid_stream_type")
    if len(boundary) > 70 or not boundary.isascii() or not boundary.isprintable():
        raise CameraUnavailable("camera_invalid_stream_type")

    reader = _StreamReader(response.aiter_raw())
    delimiter = b"--" + boundary.encode("ascii")
    await reader.until(delimiter, MAX_HEADER_BYTES)
    while True:
        trailer = await reader.until(b"\r\n", MAX_HEADER_BYTES)
        if trailer == b"--":
            return
        if trailer.strip():
            raise CameraUnavailable("camera_invalid_stream_boundary")

        headers = await reader.until(b"\r\n\r\n", MAX_HEADER_BYTES)
        length = None
        for line in headers.split(b"\r\n"):
            key, _, value = line.partition(b":")
            if key.lower() == b"content-length":
                raw = value.strip()
                if not raw.isdigit() or len(raw) > 8:
                    raise CameraUnavailable("camera_invalid_stream_length")
                length = int(raw)
                if not 0 < length <= MAX_FRAME_BYTES:
                    raise CameraUnavailable("camera_frame_too_large")

        if length is None:
            data = await reader.until(b"\r\n" + delimiter, MAX_FRAME_BYTES)
            yield image_frame(data, jpeg_only=True)
        else:
            data = await reader.exactly(length)
            yield image_frame(data, jpeg_only=True)
            if await reader.exactly(len(delimiter) + 2) != b"\r\n" + delimiter:
                raise CameraUnavailable("camera_invalid_stream_boundary")
