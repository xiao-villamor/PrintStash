"""Camera capture shares recent frames, bounds concurrent work, and ends live views cleanly."""

import asyncio
import errno
import ssl
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from printstash_core.cameras.bambu_chamber import ChamberIdentityError

from app.db.models.cameras import CameraKind
from app.modules.printing.camera_media import capture, sources
from app.modules.printing.camera_media.frames import Frame, image_frame
from app.modules.printing.camera_media.network import (
    DIRECT_CAMERA_TIMEOUT,
    GATEWAY_CAMERA_TIMEOUT,
    CameraUnavailable,
)
from tests._bounds import happens

JPEG = b"\xff\xd8\xffcamera\xff\xd9"


def _target(
    kind: CameraKind = CameraKind.HTTP_SNAPSHOT, **fields: object
) -> capture.CaptureTarget:
    source = sources.CameraSource(kind, url="http://192.168.1.1/snapshot", **fields)
    return capture.CaptureTarget(1, uuid4(), uuid4(), 0, source, "", "")


def _snapshots(
    monkeypatch: pytest.MonkeyPatch, *results: Frame | Exception
) -> list[str]:
    names: list[str] = []
    queue = list(results)

    async def snapshot(_source: object, *, name: str, **_options: object) -> Frame:
        names.append(name)
        result = queue.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(sources, "snapshot", snapshot)
    return names


def _live(monkeypatch: pytest.MonkeyPatch, frames: list[Frame | Exception]) -> None:
    async def live_frames(_source: object, **_options: object) -> AsyncIterator[Frame]:
        for item in frames:
            if isinstance(item, Exception):
                raise item
            yield item

    monkeypatch.setattr(sources, "live_frames", live_frames)


class TestCaptureTimeout:
    def test_waits_longer_for_a_gateway_producer(self) -> None:
        assert _target(CameraKind.GATEWAY).capture_timeout == GATEWAY_CAMERA_TIMEOUT
        assert _target().capture_timeout == DIRECT_CAMERA_TIMEOUT


class TestFrame:
    @pytest.mark.asyncio
    async def test_reuses_a_recent_frame(self, monkeypatch: pytest.MonkeyPatch) -> None:
        names = _snapshots(monkeypatch, image_frame(JPEG))
        runtime = capture.CameraCapture()
        target = _target()

        first = await runtime.frame(target)

        assert await runtime.frame(target) is first
        assert len(names) == 1

    @pytest.mark.asyncio
    async def test_captures_again_when_asked_for_a_fresh_frame(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        names = _snapshots(monkeypatch, image_frame(JPEG), image_frame(JPEG))
        runtime = capture.CameraCapture()
        target = _target()

        first = await runtime.frame(target)

        assert await runtime.frame(target, fresh=True) is not first
        assert names == [target.name, target.name]

    @pytest.mark.asyncio
    async def test_keeps_a_bounded_number_of_recent_frames(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        count = capture.CACHE_FRAMES + 1
        _snapshots(monkeypatch, *(image_frame(JPEG) for _ in range(count)))
        runtime = capture.CameraCapture()
        targets = [_target() for _ in range(count)]

        for target in targets:
            await runtime.frame(target)

        cached = runtime._frames  # pyright: ignore[reportPrivateUsage]
        assert len(cached) == capture.CACHE_FRAMES
        assert targets[0].cache_key not in cached

    @pytest.mark.asyncio
    async def test_reports_an_upstream_failure_as_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _snapshots(monkeypatch, OSError("secret upstream detail"))

        with pytest.raises(CameraUnavailable, match="^camera_unavailable$"):
            await capture.CameraCapture().frame(_target())

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure", "code"),
        [
            (ssl.SSLCertVerificationError("secret"), "camera_untrusted"),
            (ChamberIdentityError("chamber_identity_mismatch"), "camera_untrusted"),
            (ChamberIdentityError("chamber_tls_required"), "camera_untrusted"),
            (ConnectionRefusedError("secret"), "camera_refused"),
            (TimeoutError("secret"), "camera_timeout"),
            (httpx.ReadTimeout("secret"), "camera_timeout"),
            (OSError(errno.EHOSTUNREACH, "secret"), "camera_unreachable"),
            (OSError(errno.ENETUNREACH, "secret"), "camera_unreachable"),
            (asyncio.IncompleteReadError(b"secret", 16), "camera_closed"),
            (ConnectionResetError("secret"), "camera_closed"),
            (httpx.RemoteProtocolError("secret"), "camera_closed"),
        ],
        ids=lambda value: value if isinstance(value, str) else type(value).__name__,
    )
    async def test_names_why_the_camera_failed(
        self, monkeypatch: pytest.MonkeyPatch, failure: Exception, code: str
    ) -> None:
        _snapshots(monkeypatch, failure)

        with pytest.raises(CameraUnavailable, match=f"^{code}$"):
            await capture.CameraCapture().frame(_target())

    @pytest.mark.asyncio
    async def test_names_the_cause_behind_a_wrapped_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        wrapped = httpx.ConnectError("All connection attempts failed")
        wrapped.__cause__ = ConnectionRefusedError("secret")
        _snapshots(monkeypatch, wrapped)

        with pytest.raises(CameraUnavailable, match="^camera_refused$"):
            await capture.CameraCapture().frame(_target())

    @pytest.mark.asyncio
    async def test_does_not_blame_the_camera_for_a_gateway_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _snapshots(monkeypatch, ConnectionRefusedError("secret"))

        with pytest.raises(CameraUnavailable, match="^camera_unavailable$"):
            await capture.CameraCapture().frame(_target(CameraKind.GATEWAY))

    @pytest.mark.asyncio
    async def test_shares_a_failure_with_a_coalesced_waiter(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        release = asyncio.Event()
        entered = asyncio.Event()

        async def snapshot(*_args: object, **_options: object) -> Frame:
            entered.set()
            await release.wait()
            raise CameraUnavailable("camera_bad_response")

        monkeypatch.setattr(sources, "snapshot", snapshot)
        runtime = capture.CameraCapture()
        target = _target()
        first = asyncio.create_task(runtime.frame(target))
        await happens(entered, "the capture to reach the camera")
        second = asyncio.create_task(runtime.frame(target))
        await asyncio.sleep(0)
        release.set()

        for task in (first, second):
            with pytest.raises(CameraUnavailable, match="camera_bad_response"):
                await task

    @pytest.mark.asyncio
    async def test_refuses_a_second_concurrent_capture_of_one_camera(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        release = asyncio.Event()
        entered = asyncio.Event()

        async def snapshot(*_args: object, **_options: object) -> Frame:
            entered.set()
            await release.wait()
            return image_frame(JPEG)

        monkeypatch.setattr(sources, "snapshot", snapshot)
        runtime = capture.CameraCapture()
        target = _target()
        first = asyncio.create_task(runtime.frame(target, fresh=True))
        await happens(entered, "the capture to reach the camera")

        with pytest.raises(CameraUnavailable, match="camera_busy"):
            await runtime.frame(target, fresh=True)
        release.set()
        assert (await first).data == JPEG


class TestStream:
    @pytest.mark.asyncio
    async def test_streams_multipart_frames_until_the_source_ends(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        frame = image_frame(JPEG)
        _live(monkeypatch, [frame, frame])
        runtime = capture.CameraCapture()

        parts = [part async for part in runtime.stream(_target(CameraKind.MJPEG))]

        assert parts == [frame.multipart(), frame.multipart()]

    @pytest.mark.asyncio
    async def test_streams_nothing_from_a_snapshot_only_camera(self) -> None:
        runtime = capture.CameraCapture()

        assert [part async for part in runtime.stream(_target())] == []

    @pytest.mark.asyncio
    async def test_ends_quietly_when_the_camera_fails_mid_stream(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        frame = image_frame(JPEG)
        _live(monkeypatch, [frame, CameraUnavailable("camera_stream_ended")])
        runtime = capture.CameraCapture()

        parts = [part async for part in runtime.stream(_target(CameraKind.MJPEG))]

        assert parts == [frame.multipart()]

    @pytest.mark.asyncio
    async def test_allows_one_live_view_per_camera(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        release = asyncio.Event()

        async def live_frames(
            _source: object, **_options: object
        ) -> AsyncIterator[Frame]:
            yield image_frame(JPEG)
            await release.wait()

        monkeypatch.setattr(sources, "live_frames", live_frames)
        runtime = capture.CameraCapture()
        target = _target(CameraKind.MJPEG)
        first = runtime.stream(target)
        await anext(first)

        assert [part async for part in runtime.stream(target)] == []
        release.set()
        await first.aclose()


class TestCameraSlots:
    @pytest.mark.asyncio
    async def test_two_runtimes_share_one_capture_per_camera(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        release = asyncio.Event()
        entered = asyncio.Event()

        async def snapshot(*_args: object, **_options: object) -> Frame:
            entered.set()
            await release.wait()
            return image_frame(JPEG)

        monkeypatch.setattr(sources, "snapshot", snapshot)
        slots = capture.CameraSlots()
        target = _target()
        viewed = asyncio.create_task(capture.CameraCapture(slots).frame(target))
        await happens(entered, "the capture to reach the camera")

        with pytest.raises(CameraUnavailable, match="camera_busy"):
            await capture.CameraCapture(slots).frame(target, fresh=True)
        release.set()
        assert (await viewed).data == JPEG

    @pytest.mark.asyncio
    async def test_background_captures_never_reuse_a_gateway_stream(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        names = _snapshots(monkeypatch, image_frame(JPEG), image_frame(JPEG))
        target = _target(CameraKind.GATEWAY)

        await capture.CameraCapture().frame(target)
        await capture.CameraCapture(stream_suffix="-job").frame(target)

        assert names == [target.name, f"{target.name}-job"]
