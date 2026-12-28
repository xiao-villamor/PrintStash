"""Background work photographs the camera a printer shows first, or says why not."""

import pytest

from app.db.models import PrinterProvider
from app.db.models.cameras import CameraKind
from app.modules.printing.camera_frames import capture_primary_frame
from app.modules.printing.camera_media import sources
from app.modules.printing.camera_media.frames import Frame, image_frame
from app.modules.printing.camera_media.network import CameraUnavailable
from tests.factories import jpeg_bytes


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """The address of every camera asked for a frame, in order."""
    urls: list[str | None] = []

    async def snapshot(source: sources.CameraSource, **_options: object) -> Frame:
        urls.append(source.url)
        return image_frame(jpeg_bytes())

    monkeypatch.setattr(sources, "snapshot", snapshot)
    return urls


class TestCapturePrimaryFrame:
    @pytest.mark.asyncio
    async def test_photographs_the_primary_camera(
        self, make_printer, make_printer_camera, asked
    ) -> None:
        printer = make_printer()
        make_printer_camera(printer.id, "A side", url="http://side.invalid/a")
        make_printer_camera(
            printer.id, "Bed", url="http://bed.invalid/b", is_primary=True
        )

        frame = await capture_primary_frame(printer.id)

        assert asked == ["http://bed.invalid/b"]
        assert frame is not None
        assert frame.data == jpeg_bytes()

    @pytest.mark.asyncio
    async def test_photographs_the_first_enabled_camera_without_a_primary(
        self, make_printer, make_printer_camera, asked
    ) -> None:
        printer = make_printer()
        make_printer_camera(printer.id, "A off", url="http://a.invalid", enabled=False)
        make_printer_camera(printer.id, "C later", url="http://c.invalid")
        make_printer_camera(printer.id, "B first", url="http://b.invalid")

        await capture_primary_frame(printer.id)

        assert asked == ["http://b.invalid"]

    @pytest.mark.asyncio
    async def test_returns_nothing_without_an_enabled_camera(
        self, make_printer, make_printer_camera, asked
    ) -> None:
        printer, other = make_printer(), make_printer()
        make_printer_camera(printer.id, enabled=False)
        make_printer_camera(other.id)

        assert await capture_primary_frame(printer.id) is None
        assert asked == []

    @pytest.mark.asyncio
    async def test_returns_nothing_for_a_removed_printer(
        self, make_printer, make_printer_camera, asked
    ) -> None:
        printer = make_printer(trashed=True)
        make_printer_camera(printer.id)

        assert await capture_primary_frame(printer.id) is None
        assert asked == []

    @pytest.mark.asyncio
    async def test_asks_the_camera_again_every_time(
        self, make_printer, make_printer_camera, asked
    ) -> None:
        printer = make_printer()
        make_printer_camera(printer.id, url="http://bed.invalid")

        await capture_primary_frame(printer.id)
        await capture_primary_frame(printer.id)

        assert asked == ["http://bed.invalid"] * 2

    @pytest.mark.asyncio
    async def test_raises_when_the_camera_does_not_answer(
        self, make_printer, make_printer_camera, monkeypatch
    ) -> None:
        async def silent(*_args: object, **_options: object) -> Frame:
            raise OSError("no route to host")

        monkeypatch.setattr(sources, "snapshot", silent)
        printer = make_printer()
        make_printer_camera(printer.id)

        with pytest.raises(CameraUnavailable, match="camera_unavailable"):
            await capture_primary_frame(printer.id)

    @pytest.mark.asyncio
    async def test_raises_when_the_printer_lost_its_connection_details(
        self, make_printer, make_printer_camera, asked
    ) -> None:
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN, bambu_host=None)
        make_printer_camera(
            printer.id,
            kind=CameraKind.BAMBU_CHAMBER,
            url=None,
            stream_url=None,
            credential=None,
        )

        with pytest.raises(CameraUnavailable):
            await capture_primary_frame(printer.id)

        assert asked == []
