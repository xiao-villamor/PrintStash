"""Unit tests for representative source-cover image normalization."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.core.config import _overlay
from app.modules.media import source_cover_processing


def _image_bytes(
    image_format: str = "PNG", *, size: tuple[int, int] = (800, 600), **save_kwargs
) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "navy").save(buffer, format=image_format, **save_kwargs)
    return buffer.getvalue()


class TestProcessSourceCoverUpload:
    def test_rejects_fully_transparent_covers(self) -> None:
        buffer = io.BytesIO()
        Image.new("RGBA", (8, 8)).save(buffer, format="PNG")

        with pytest.raises(
            source_cover_processing.SourceCoverProcessingError,
            match="^source_cover_invalid$",
        ):
            source_cover_processing.process_source_cover_upload(
                buffer.getvalue(), "image/png"
            )

    @pytest.mark.parametrize(
        ("content_type", "image_format"),
        [
            ("image/jpeg", "JPEG"),
            ("image/png", "PNG"),
            ("image/webp", "WEBP"),
            ("image/gif", "GIF"),
        ],
    )
    def test_normalizes_each_allowed_source_format_to_webp(
        self, content_type: str, image_format: str
    ) -> None:
        processed = source_cover_processing.process_source_cover_upload(
            _image_bytes(image_format), content_type
        )

        assert processed.content_type == "image/webp"
        with Image.open(io.BytesIO(processed.data)) as output:
            assert output.format == "WEBP"

    def test_keeps_source_resolution_for_large_surfaces(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 320)

        processed = source_cover_processing.process_source_cover_upload(
            _image_bytes("PNG"), "image/png"
        )

        with Image.open(io.BytesIO(processed.data)) as output:
            assert output.size == (800, 600)

    def test_strips_every_metadata_block_from_the_source(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A cover comes from a third-party page, so its metadata is untrusted input
        # we would otherwise re-serve to every viewer.
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 320)
        source = _image_bytes("PNG", pnginfo=_png_info("do not retain"))

        processed = source_cover_processing.process_source_cover_upload(
            source, "image/png"
        )

        with Image.open(io.BytesIO(processed.data)) as output:
            assert "comment" not in output.info
            assert "exif" not in output.info
            assert "icc_profile" not in output.info

    def test_produces_deterministic_webp_bytes(self) -> None:
        source = _image_bytes("PNG")

        first = source_cover_processing.process_source_cover_upload(source, "image/png")
        second = source_cover_processing.process_source_cover_upload(
            source, "image/png"
        )

        assert first == second


def _png_info(comment: str):
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("comment", comment)
    return info


class TestValidateSourceCover:
    @pytest.mark.parametrize(
        ("content_type", "payload"),
        [
            ("image/gif", _image_bytes()),
            ("image/png", _image_bytes("JPEG")),
            ("image/png", b"not an image"),
            (None, _image_bytes()),
        ],
    )
    def test_rejects_invalid_content_type_or_image_before_conversion(
        self, monkeypatch: pytest.MonkeyPatch, content_type: str | None, payload: bytes
    ) -> None:
        monkeypatch.setattr(
            source_cover_processing,
            "encode_rendered_pixels",
            lambda *_args, **_kwargs: pytest.fail(
                "invalid source cover reached conversion"
            ),
        )

        with pytest.raises(source_cover_processing.SourceCoverProcessingError) as exc:
            source_cover_processing.process_source_cover_upload(payload, content_type)

        assert str(exc.value) == "source_cover_invalid"

    def test_rejects_payload_over_byte_limit_before_decoding(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            source_cover_processing,
            "MAX_SOURCE_COVER_BYTES",
            32,
        )
        monkeypatch.setattr(
            "PIL.Image.open",
            lambda _data: pytest.fail("oversized source was decoded"),
        )

        with pytest.raises(source_cover_processing.SourceCoverProcessingError) as exc:
            source_cover_processing.process_source_cover_upload(b"x" * 33, "image/png")

        assert str(exc.value) == "source_cover_invalid"

    def test_rejects_decoded_image_over_pixel_limit_before_conversion(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(source_cover_processing, "MAX_SOURCE_COVER_PIXELS", 100)
        monkeypatch.setattr(
            source_cover_processing,
            "encode_rendered_pixels",
            lambda *_args, **_kwargs: pytest.fail(
                "oversized source cover reached conversion"
            ),
        )

        with pytest.raises(source_cover_processing.SourceCoverProcessingError) as exc:
            source_cover_processing.process_source_cover_upload(
                _image_bytes(size=(11, 10)), "image/png"
            )

        assert str(exc.value) == "source_cover_invalid"

    def test_redacts_pillow_decompression_bomb_warning(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1)

        with pytest.raises(source_cover_processing.SourceCoverProcessingError) as exc:
            source_cover_processing.process_source_cover_upload(
                _image_bytes(size=(2, 1)), "image/png"
            )

        assert str(exc.value) == "source_cover_invalid"

    @pytest.mark.parametrize(
        "payload", [_image_bytes()[:-16], _image_bytes()[:8] + b"\xff" * 64]
    )
    def test_redacts_truncated_decode_failures(self, payload: bytes) -> None:
        with pytest.raises(source_cover_processing.SourceCoverProcessingError) as exc:
            source_cover_processing.process_source_cover_upload(payload, "image/png")

        assert str(exc.value) == "source_cover_invalid"


class TestGalleryGifProcessing:
    def test_gif_gallery_uses_only_the_first_frame(self):
        buffer = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(
            buffer,
            format="GIF",
            save_all=True,
            append_images=[Image.new("RGB", (8, 8), "blue")],
            duration=100,
            loop=0,
        )
        processed = source_cover_processing.process_source_cover_upload(
            buffer.getvalue(), "image/gif"
        )
        with Image.open(io.BytesIO(processed.data)) as image:
            assert getattr(image, "n_frames", 1) == 1
            red, green, blue = image.convert("RGB").getpixel(
                (image.width // 2, image.height // 2)
            )
            assert red > 200 and green < 30 and blue < 30


class TestMultiPictureJpeg:
    def test_multipicture_jpeg_uses_the_primary_photo(self):
        source = _image_bytes(
            "MPO",
            size=(8, 8),
            save_all=True,
            append_images=[Image.new("RGB", (8, 8), "yellow")],
        )
        with Image.open(io.BytesIO(source)) as input_image:
            assert input_image.format == "MPO"

        processed = source_cover_processing.process_source_cover_upload(
            source, "image/jpeg"
        )

        with Image.open(io.BytesIO(processed.data)) as output:
            assert output.format == "WEBP"
            assert getattr(output, "n_frames", 1) == 1
            red, green, blue = output.convert("RGB").getpixel(
                (output.width // 2, output.height // 2)
            )
            assert blue > 90 and red < 30 and green < 30
