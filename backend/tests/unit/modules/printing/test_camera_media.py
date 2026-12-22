"""Camera network policy and bounded media contracts."""

import asyncio
import ssl
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from printstash_core.cameras import bambu_chamber
from printstash_core.networking.url_safety import PinnedTarget

from app.db.models.cameras import CameraHardware, CameraKind, CameraTranscode
from app.modules.printing.camera_media import capture, network, sources
from app.modules.printing.camera_media.frames import image_frame, mjpeg_frames
from tests._bounds import happens


class Stream(httpx.AsyncByteStream):
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for offset in range(0, len(self.data), 7):
            yield self.data[offset : offset + 7]


class TestCameraMedia:
    @pytest.mark.parametrize(
        "ip",
        [
            "127.0.0.1",
            "169.254.169.254",
            "0.0.0.0",
            "224.1.1.1",
            "100.100.100.200",
            "::",
            "::1",
            "fd00:ec2::254",
            "fe80::1",
            "::ffff:192.168.1.2",
        ],
    )
    def test_never_allow_sensitive_addresses(self, ip: str) -> None:
        assert not network.allows_camera_ip(ip, "0.0.0.0/0,::/0")

    @pytest.mark.asyncio
    async def test_multipart_extracts_only_valid_bounded_jpegs(
        self,
    ) -> None:
        jpeg = b"\xff\xd8\xffcamera\xff\xd9"
        boundary = b"--camera\r\n"
        body = (
            boundary + b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n" + boundary
        )
        body += b"Content-Length: 5242881\r\n\r\n"
        response = httpx.Response(
            200,
            headers={"Content-Type": 'multipart/x-mixed-replace; boundary="camera"'},
            stream=Stream(body),
        )
        frames = mjpeg_frames(response)
        assert (await anext(frames)).data == jpeg
        with pytest.raises(network.CameraUnavailable, match="camera_frame_too_large"):
            await anext(frames)

    def test_gateway_options_allow_only_network_inputs(
        self,
    ) -> None:
        for source in (
            "exec:command",
            "ffmpeg:/local/file",
            "ffmpeg:http://camera/#raw=argument",
            "rtsp://camera/\n",
        ):
            with pytest.raises(ValueError):
                sources.split_gateway_source(source)
        assert (
            sources.split_gateway_source(
                "rtspx://bblp:secret@camera:322/streaming/live/1"
            )[0]
            is False
        )
        assert (
            sources._transcode_options(CameraTranscode.MJPEG, CameraHardware.AUTO)
            == "#video=mjpeg#hardware"
        )
        assert (
            sources._transcode_options(CameraTranscode.H264, CameraHardware.VAAPI)
            == "#video=h264#hardware=vaapi"
        )
        assert (
            sources._transcode_options(CameraTranscode.H264, CameraHardware.QSV)
            == "#video=h264/qsv"
        )

    @pytest.mark.asyncio
    async def test_concurrent_frames_share_one_capture_per_version(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        pending = asyncio.Event()
        entered = asyncio.Event()
        calls = 0

        async def snapshot(*args: object, **kwargs: object):
            nonlocal calls
            calls += 1
            entered.set()
            await pending.wait()
            return image_frame(b"\xff\xd8\xffcamera\xff\xd9")

        monkeypatch.setattr(sources, "snapshot", snapshot)
        runtime = capture.CameraCapture()
        camera = uuid4()
        source = sources.CameraSource(
            CameraKind.HTTP_SNAPSHOT, "http://192.168.1.1/snapshot"
        )
        target = capture.CaptureTarget(1, camera, uuid4(), 0, source, "", "")
        async with asyncio.TaskGroup() as group:
            first = group.create_task(runtime.frame(target))
            await happens(entered, "the capture to reach the camera")
            second = group.create_task(runtime.frame(target))
            pending.set()
        assert first.result() is second.result()
        assert calls == 1

        edited = capture.CaptureTarget(1, camera, uuid4(), 0, source, "", "")
        assert await runtime.frame(edited) is not first.result()
        assert calls == 2

    @pytest.mark.asyncio
    async def test_bambu_chamber_authenticates_the_pinned_printer(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        jpeg = b"\xff\xd8\xffframe\xff\xd9"
        reader = asyncio.StreamReader()
        reader.feed_data(len(jpeg).to_bytes(4, "little") + b"\0" * 12 + jpeg)
        reader.feed_eof()
        writer = Mock()
        writer.drain = AsyncMock()
        writer.get_extra_info.return_value = peer = Mock(spec=ssl.SSLObject)
        peer.getpeercert.return_value = {"subject": ((("commonName", "serial"),),)}
        dial = AsyncMock(return_value=(reader, writer))
        monkeypatch.setattr(bambu_chamber.asyncio, "open_connection", dial)
        target = PinnedTarget(
            "https://printer.local:6000", "printer.local", 6000, "192.168.1.40"
        )
        result = await bambu_chamber.read_frame(
            target, "serial", "abcdef12", max_bytes=1024
        )
        assert result == jpeg
        assert dial.await_args is not None
        assert dial.await_args.args == ("192.168.1.40", 6000)
        assert dial.await_args.kwargs["server_hostname"] == "serial"
        writer.write.assert_called_once_with(
            b"\x40\0\0\0\0\x30\0\0"
            + b"\0" * 8
            + b"bblp"
            + b"\0" * 28
            + b"abcdef12"
            + b"\0" * 24
        )
        writer.transport.abort.assert_called_once()

        peer.getpeercert.return_value = {"subject": ((("commonName", "other"),),)}
        writer.reset_mock()
        with pytest.raises(OSError, match="chamber_identity_mismatch"):
            await bambu_chamber.read_frame(target, "serial", "abcdef12", max_bytes=1024)
        writer.write.assert_not_called()
        writer.transport.abort.assert_called_once()


class TestCameraSlots:
    def test_shared_camera_slots_are_released_after_disconnect(
        self, tmp_path, monkeypatch
    ):
        from app.core.config import ProcessRole, _overlay

        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        monkeypatch.setitem(_overlay, "db_url", "postgresql://localhost/test")
        monkeypatch.setitem(_overlay, "process_role", ProcessRole.API)
        monkeypatch.setitem(_overlay, "shared_storage", True)
        first, second = capture.CameraCapture(), capture.CameraCapture()
        camera = uuid4()
        with first._slot(camera, live=True):
            with pytest.raises(network.CameraUnavailable, match="camera_busy"):
                with second._slot(camera, live=True):
                    pytest.fail("two live connections for one camera")
            with second._slot(camera):
                with pytest.raises(network.CameraUnavailable, match="camera_busy"):
                    with first._slot(camera):
                        pytest.fail("two concurrent snapshots for one camera")
        with second._slot(camera, live=True):
            assert camera in second._live
