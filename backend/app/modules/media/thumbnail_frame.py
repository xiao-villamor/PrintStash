"""Shared framing before the single WebP encode of a thumbnail."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from PIL import Image


def normalize_frame(
    rgba: Image.Image,
    alpha_bounds: tuple[int, int, int, int],
    width: int,
    height: int,
    *,
    source_had_alpha: bool,
) -> Image.Image:
    """Keep the original object only if no framing operation was necessary."""
    from PIL import Image
    from printstash_core.mesh.preview_profile import PREVIEW_PROFILE

    canonical_with_safe_border = (
        source_had_alpha
        and rgba.size == (width, height)
        and alpha_bounds[0] > 0
        and alpha_bounds[1] > 0
        and alpha_bounds[2] < width
        and alpha_bounds[3] < height
        and 0.76
        <= max(
            (alpha_bounds[2] - alpha_bounds[0]) / width,
            (alpha_bounds[3] - alpha_bounds[1]) / height,
        )
        <= 0.84
    )
    if canonical_with_safe_border:
        return rgba
    rgba = rgba.crop(alpha_bounds)
    margin = PREVIEW_PROFILE.margin_fraction
    content_size = (
        max(round(width * (1 - 2 * margin)), 1),
        max(round(height * (1 - 2 * margin)), 1),
    )
    scale = min(
        content_size[0] / rgba.width,
        content_size[1] / rgba.height,
    )
    normalized_size = (
        max(round(rgba.width * scale), 1),
        max(round(rgba.height * scale), 1),
    )
    if rgba.size != normalized_size:
        rgba = rgba.resize(normalized_size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    offset = (
        (width - rgba.width) // 2,
        (height - rgba.height) // 2,
    )
    canvas.alpha_composite(rgba, dest=offset)
    return canvas


def encode_stl_frame(rgba: Image.Image, output_format: Literal["PNG", "WEBP"]) -> bytes:
    """Frame the lossless raster before compressing a library thumbnail.

    Explicit PNG consumers still receive the original unframed raster.
    """
    from printstash_core.mesh.rasterizer import RenderedPixels, encode_rendered_pixels

    if output_format == "WEBP":
        bounds = rgba.getchannel("A").getbbox()
        if bounds is None:
            raise ValueError("thumbnail_empty")
        rgba = normalize_frame(
            rgba, bounds, rgba.width, rgba.height, source_had_alpha=True
        )
    return encode_rendered_pixels(
        RenderedPixels(rgba.width, rgba.height, rgba.tobytes()),
        output_format=output_format,
    )
