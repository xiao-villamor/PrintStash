"""Capture from the camera itself or through go2rtc's private media API."""

import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from printstash_core.cameras.bambu_chamber import read_frame

from app.db.models.cameras import CameraHardware, CameraKind, CameraTranscode
from app.modules.printing.camera_media.frames import (
    MAX_FRAME_BYTES,
    Frame,
    image_frame,
    mjpeg_frames,
)
from app.modules.printing.camera_media.gateway import GatewayStreams
from app.modules.printing.camera_media.network import (
    GATEWAY_CAMERA_TIMEOUT,
    CameraUnavailable,
    bounded_body,
    camera_client,
    camera_target,
    gateway_target,
    http_auth,
)

GATEWAY_SCHEMES = frozenset(
    {"http", "https", "rtsp", "rtsps", "rtspx", "rtmp", "onvif", "homekit"}
)
FFMPEG_SCHEMES = frozenset({"http", "https", "rtsp", "rtsps", "rtmp"})
DEFAULT_GATEWAY_PORTS = {
    "http": 80,
    "https": 443,
    "rtsp": 554,
    "rtsps": 322,
    "rtspx": 322,
    "rtmp": 1935,
    "onvif": 80,
    "homekit": 80,
}


@dataclass(frozen=True)
class CameraSource:
    kind: CameraKind
    url: str | None = field(default=None, repr=False)
    stream_url: str | None = field(default=None, repr=False)
    credential: str | None = field(default=None, repr=False)
    serial: str | None = None
    transcode: CameraTranscode = CameraTranscode.NONE
    hardware: CameraHardware = CameraHardware.NONE

    @property
    def can_live(self) -> bool:
        return (
            self.kind == CameraKind.MJPEG
            or self.stream_url is not None
            or (self.through_gateway and self.transcode != CameraTranscode.H264)
        )

    @property
    def through_gateway(self) -> bool:
        """Only go2rtc reads RTSP, whichever printer or person named the address."""
        return self.kind == CameraKind.GATEWAY or (self.url or "").startswith("rtspx:")


def split_gateway_source(source: str) -> tuple[bool, str]:
    ffmpeg = source.startswith("ffmpeg:")
    url = source.removeprefix("ffmpeg:")
    parts = urlsplit(url)
    # Restrict FFmpeg to remote media inputs and generate its options ourselves.
    # go2rtc uses fragments as an options language, so accept only data URLs here.
    if (
        parts.scheme not in (FFMPEG_SCHEMES if ffmpeg else GATEWAY_SCHEMES)
        or not parts.hostname
        or parts.port == 0
        or parts.fragment
        or any(ord(char) < 33 or ord(char) == 127 for char in source)
    ):
        raise ValueError("invalid_gateway_source")
    return ffmpeg, url


def _transcode_options(transcode: CameraTranscode, hardware: CameraHardware) -> str:
    if transcode == CameraTranscode.NONE:
        return ""
    if hardware == CameraHardware.QSV:
        # go2rtc exposes QSV through codec templates. Its native hardware map
        # only selects QSV through DXVA2, so Linux uses our explicit template.
        return f"#video={transcode}/qsv"
    hardware_option = {
        CameraHardware.NONE: "",
        CameraHardware.AUTO: "#hardware",
    }.get(hardware, f"#hardware={hardware}")
    return f"#video={transcode}{hardware_option}"


async def _pinned_gateway_source(source: CameraSource, networks: str) -> str:
    if source.url is None:
        raise CameraUnavailable("camera_source_missing")
    ffmpeg, url = split_gateway_source(source.url)
    parts = urlsplit(url)
    host = parts.hostname
    if host is None:
        raise CameraUnavailable("camera_source_missing")
    port = parts.port or DEFAULT_GATEWAY_PORTS[parts.scheme]
    probe_host = f"[{host}]" if ":" in host else host
    target = await camera_target(f"http://{probe_host}:{port}", networks)
    pinned = f"[{target.ip}]" if ":" in target.ip else target.ip

    userinfo, delimiter, _ = parts.netloc.rpartition("@")
    if source.credential is not None:
        _, username, password = json.loads(source.credential)
        userinfo = f"{quote(username, safe='')}:{quote(password, safe='')}"
        delimiter = "@"
    authority = f"{userinfo}{delimiter}{pinned}"
    if parts.port is not None or parts.scheme in {"rtspx", "rtsps"}:
        authority += f":{port}"
    pinned_url = urlunsplit((parts.scheme, authority, parts.path, parts.query, ""))
    if ffmpeg:
        # go2rtc's FFmpeg producer needs an explicit output codec.
        options = _transcode_options(source.transcode, source.hardware) or "#video=copy"
        return f"ffmpeg:{pinned_url}{options}"
    return pinned_url


@asynccontextmanager
async def gateway_response(
    source: CameraSource,
    *,
    networks: str,
    gateway_url: str,
    name: str,
    live: bool,
    registry: GatewayStreams,
) -> AsyncIterator[httpx.Response]:
    if not gateway_url:
        raise CameraUnavailable("camera_gateway_unconfigured")
    gateway = await gateway_target(gateway_url)
    root = gateway.url.rstrip("/")
    media_source = await _pinned_gateway_source(source, networks)
    registrations = {name: media_source}
    if source.transcode != CameraTranscode.NONE and not media_source.startswith(
        "ffmpeg:"
    ):
        options = _transcode_options(source.transcode, source.hardware)
        derived = f"{name}-video"
        registrations[derived] = f"ffmpeg:{name}{options}"
        name = derived
    path = "stream.mjpeg" if live else "frame.jpeg"
    async with (
        camera_client(gateway, timeout=GATEWAY_CAMERA_TIMEOUT) as client,
        registry.acquire(client, root, gateway.ip, registrations),
        client.stream("GET", f"{root}/api/{path}", params={"src": name}) as response,
    ):
        yield response


@asynccontextmanager
async def _direct_response(
    url: str | None, credential: str | None, networks: str
) -> AsyncIterator[httpx.Response]:
    if url is None:
        raise CameraUnavailable("camera_source_missing")
    target = await camera_target(url, networks)
    async with (
        camera_client(target) as client,
        client.stream("GET", target.url, auth=http_auth(credential)) as response,
    ):
        yield response


async def snapshot(
    source: CameraSource,
    *,
    networks: str,
    gateway_url: str,
    name: str,
    registry: GatewayStreams,
) -> Frame:
    if source.through_gateway:
        async with gateway_response(
            source,
            networks=networks,
            gateway_url=gateway_url,
            name=name,
            live=False,
            registry=registry,
        ) as response:
            return image_frame(
                await bounded_body(response, MAX_FRAME_BYTES), jpeg_only=True
            )

    if source.kind == CameraKind.BAMBU_CHAMBER:
        if source.serial is None or source.credential is None or source.url is None:
            raise CameraUnavailable("camera_printer_connection_missing")
        target = await camera_target(source.url, networks)
        data = await read_frame(
            target, source.serial, source.credential, max_bytes=MAX_FRAME_BYTES
        )
        return image_frame(data, jpeg_only=True)

    if source.kind == CameraKind.MJPEG or source.url is None:
        async with aclosing(
            live_frames(
                source,
                networks=networks,
                gateway_url=gateway_url,
                name=name,
                registry=registry,
            )
        ) as frames:
            frame = await anext(frames, None)
            if frame is None:
                raise CameraUnavailable("camera_stream_ended")
            return frame

    async with _direct_response(source.url, source.credential, networks) as response:
        return image_frame(await bounded_body(response, MAX_FRAME_BYTES))


async def live_frames(
    source: CameraSource,
    *,
    networks: str,
    gateway_url: str,
    name: str,
    registry: GatewayStreams,
) -> AsyncGenerator[Frame]:
    response_context = (
        gateway_response(
            source,
            networks=networks,
            gateway_url=gateway_url,
            name=name,
            live=True,
            registry=registry,
        )
        if source.through_gateway
        else _direct_response(
            source.stream_url or source.url, source.credential, networks
        )
    )
    async with response_context as response, aclosing(mjpeg_frames(response)) as frames:
        async for frame in frames:
            yield frame
