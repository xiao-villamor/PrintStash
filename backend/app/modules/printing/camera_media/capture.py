"""Request-owned camera capacity and short-lived snapshot coalescing."""

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, contextmanager
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from uuid import UUID

import httpx

from app.core.topology import shared_runtime, try_lease
from app.db.models.cameras import CameraKind
from app.modules.printing.camera_media import sources
from app.modules.printing.camera_media.frames import Frame
from app.modules.printing.camera_media.gateway import GatewayStreams
from app.modules.printing.camera_media.network import (
    DIRECT_CAMERA_TIMEOUT,
    GATEWAY_CAMERA_TIMEOUT,
    CameraUnavailable,
    CaptureFailure,
    capture_failure,
)

LIVE_SECONDS = 30
CACHE_SECONDS = 5
CACHE_FRAMES = 16
CAPTURE_LIMIT = 12
LIVE_LIMIT = 8
EXPECTED_FAILURES = (
    httpx.HTTPError,
    TimeoutError,
    OSError,
    ValueError,
    UnicodeError,
    asyncio.IncompleteReadError,
    NotImplementedError,
    KeyError,
)


@dataclass(frozen=True)
class CaptureTarget:
    printer_id: int
    camera_id: UUID
    version: UUID
    printer_version: int
    source: sources.CameraSource
    networks: str
    gateway_url: str

    @property
    def name(self) -> str:
        # Capture configuration revisions cannot race over the same gateway stream.
        return f"ps-{self.camera_id.hex}-{self.version.hex}-{self.printer_version}"

    @property
    def capture_timeout(self) -> float:
        if self.source.kind == CameraKind.GATEWAY:
            # Producers can wait for an encoder startup or the next keyframe.
            return GATEWAY_CAMERA_TIMEOUT
        return DIRECT_CAMERA_TIMEOUT

    @property
    def cache_key(self) -> tuple[UUID, UUID, int]:
        return self.camera_id, self.version, self.printer_version


class CameraSlots:
    """Capacity shared by every capture in this process, whichever loop runs it."""

    def __init__(self) -> None:
        self._guard = Lock()
        self._active: dict[UUID, int] = {}
        self._live: set[UUID] = set()
        self._count = 0

    def _claim(self, camera_id: UUID, *, live: bool) -> None:
        with self._guard:
            running = self._active.get(camera_id, 0)
            if (
                self._count >= CAPTURE_LIMIT
                or running >= (2 if live or camera_id in self._live else 1)
                or (live and (camera_id in self._live or len(self._live) >= LIVE_LIMIT))
            ):
                raise CameraUnavailable("camera_busy")
            self._count += 1
            self._active[camera_id] = running + 1
            if live:
                self._live.add(camera_id)

    def _free(self, camera_id: UUID, *, live: bool) -> None:
        with self._guard:
            self._count -= 1
            if live:
                self._live.remove(camera_id)
            if self._active[camera_id] == 1:
                del self._active[camera_id]
            else:
                self._active[camera_id] -= 1

    @contextmanager
    def hold(self, camera_id: UUID, *, live: bool = False) -> Iterator[None]:
        self._claim(camera_id, live=live)
        lease = None
        try:
            # A camera permits one snapshot alongside one live stream. The
            # corresponding gateway registrations have separate lifetimes.
            if shared_runtime():
                kind = "live" if live else "frame"
                lease = try_lease(f"camera-{camera_id.hex}-{kind}")
                if lease is None:
                    raise CameraUnavailable("camera_busy")
            yield
        finally:
            if lease is not None:
                lease.close()
            self._free(camera_id, live=live)


PROCESS_SLOTS = CameraSlots()


class CameraCapture:
    def __init__(
        self, slots: CameraSlots | None = None, *, stream_suffix: str = ""
    ) -> None:
        self._gateway = GatewayStreams()
        self._slots = CameraSlots() if slots is None else slots
        self._stream_suffix = stream_suffix
        self._frames: OrderedDict[tuple[UUID, UUID, int], tuple[float, Frame]] = (
            OrderedDict()
        )
        self._pending: dict[tuple[UUID, UUID, int], asyncio.Future[Frame | str]] = {}

    async def frame(self, target: CaptureTarget, *, fresh: bool = False) -> Frame:
        key = target.cache_key
        if fresh:
            return await self._capture(target)
        cached = self._frames.get(key)
        if cached is not None and monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
        pending = self._pending.get(key)
        if pending is not None:
            result = await asyncio.shield(pending)
            if isinstance(result, str):
                raise CameraUnavailable(result)
            return result

        result = asyncio.get_running_loop().create_future()
        self._pending[key] = result
        try:
            frame = await self._capture(target)
            self._frames[key] = (monotonic(), frame)
            self._frames.move_to_end(key)
            while len(self._frames) > CACHE_FRAMES:
                self._frames.popitem(last=False)
            result.set_result(frame)
            return frame
        except CameraUnavailable as exc:
            result.set_result(str(exc))
            raise
        finally:
            if not result.done():
                result.set_result(CaptureFailure.UNAVAILABLE)
            del self._pending[key]

    async def _capture(self, target: CaptureTarget) -> Frame:
        try:
            with self._slots.hold(target.camera_id):
                async with asyncio.timeout(target.capture_timeout):
                    return await sources.snapshot(
                        target.source,
                        networks=target.networks,
                        gateway_url=target.gateway_url,
                        name=f"{target.name}{self._stream_suffix}",
                        registry=self._gateway,
                    )
        except EXPECTED_FAILURES as error:
            raise CameraUnavailable(
                CaptureFailure.UNAVAILABLE
                if target.source.through_gateway
                else capture_failure(error)
            ) from None

    async def stream(self, target: CaptureTarget) -> AsyncIterator[bytes]:
        if not target.source.can_live:
            return
        try:
            with self._slots.hold(target.camera_id, live=True):
                async with aclosing(
                    sources.live_frames(
                        target.source,
                        networks=target.networks,
                        gateway_url=target.gateway_url,
                        name=f"{target.name}-live" if shared_runtime() else target.name,
                        registry=self._gateway,
                    )
                ) as frames:
                    end = monotonic() + LIVE_SECONDS
                    while (remaining := end - monotonic()) > 0:
                        async with asyncio.timeout(
                            min(target.capture_timeout, remaining)
                        ):
                            frame = await anext(frames, None)
                        if frame is None:
                            return
                        yield frame.multipart()
        except (CameraUnavailable, *EXPECTED_FAILURES):
            # The response has started. EOF tells the browser to retain its last
            # image and reauthorize on its next request.
            return
